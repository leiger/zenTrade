"""XMonitor database tables and queries."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import aiosqlite

from app.database import get_db, fetchall

XMONITOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS xmonitor_strategy_instances (
    id             TEXT PRIMARY KEY,
    strategy_type  TEXT NOT NULL,
    name           TEXT NOT NULL,
    enabled        INTEGER NOT NULL DEFAULT 1,
    params         TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    stage          TEXT NOT NULL DEFAULT 'live'
);

CREATE TABLE IF NOT EXISTS xmonitor_trackings (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    start_date     TEXT NOT NULL,
    end_date       TEXT NOT NULL,
    market_link    TEXT,
    is_active      INTEGER NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_alerts (
    id                     TEXT PRIMARY KEY,
    strategy_instance_id   TEXT NOT NULL REFERENCES xmonitor_strategy_instances(id) ON DELETE CASCADE,
    strategy_type          TEXT NOT NULL,
    tracking_id            TEXT NOT NULL,
    bracket                TEXT,
    trigger_data           TEXT NOT NULL DEFAULT '{}',
    message                TEXT NOT NULL,
    polymarket_url         TEXT NOT NULL DEFAULT '',
    feedback               TEXT CHECK(feedback IN ('yes','no')),
    feedback_note          TEXT,
    created_at             TEXT NOT NULL,
    feedback_at            TEXT,
    push_sent              INTEGER NOT NULL DEFAULT 0,
    shadow                 INTEGER NOT NULL DEFAULT 0,
    side                   TEXT,
    entry_price            REAL,
    outcome                TEXT,
    final_count            INTEGER,
    settled_at             TEXT
);

CREATE TABLE IF NOT EXISTS xmonitor_push_subscriptions (
    id         TEXT PRIMARY KEY,
    endpoint   TEXT NOT NULL UNIQUE,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_notes (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    content    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_api_health (
    id              TEXT PRIMARY KEY,
    api_name        TEXT NOT NULL,
    status          TEXT NOT NULL CHECK(status IN ('ok','error','timeout')),
    error_message   TEXT,
    response_time_ms INTEGER,
    checked_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_historical_posts (
    id             TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    platform_id    TEXT NOT NULL,
    content        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    imported_at    TEXT NOT NULL,
    metrics        TEXT,
    raw_data       TEXT NOT NULL,
    last_seen_at   TEXT,
    missing_since  TEXT
);

CREATE TABLE IF NOT EXISTS xmonitor_trade_tags (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    color      TEXT NOT NULL DEFAULT '#3b82f6',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_trade_records (
    id              TEXT PRIMARY KEY,
    remaining_time  TEXT NOT NULL DEFAULT '',
    amount          REAL NOT NULL DEFAULT 0.0,
    price           REAL NOT NULL DEFAULT 0.0,
    remain          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS xmonitor_trade_record_tags (
    record_id TEXT NOT NULL REFERENCES xmonitor_trade_records(id) ON DELETE CASCADE,
    tag_id    TEXT NOT NULL REFERENCES xmonitor_trade_tags(id) ON DELETE CASCADE,
    PRIMARY KEY (record_id, tag_id)
);
"""

# 一次性迁移的执行记录：迁移只跑一次，之后用户的手动改动不会被再次覆盖
MIGRATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS xmonitor_migrations (
    id         TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);
"""

SETTLEMENT_NO_DEFAULT_PARAMS = {
    "remaining_hours": 72, "min_gap": 40, "pace_multiple": 2.5,
    "max_no_price": 99.5, "remind_interval_minutes": 120,
}

SEED_STRATEGIES = """
INSERT OR IGNORE INTO xmonitor_strategy_instances (id, strategy_type, name, enabled, params, created_at, updated_at, stage)
VALUES
    ('default-silent-6h',  'silent_period',  '沉默6h提醒',      1, '{"silence_hours":6,"remind_interval_minutes":60}',                       '{now}', '{now}', 'live'),
    ('default-tail-99',    'tail_sweep',     '扫尾99%',         1, '{"min_yes_price":99}',                                                    '{now}', '{now}', 'shadow'),
    ('default-settle-12h', 'settlement_no',  '结算NO 动态gap',   1, '{"remaining_hours":72,"min_gap":40,"pace_multiple":2.5,"max_no_price":99.5,"remind_interval_minutes":120}', '{now}', '{now}', 'shadow'),
    ('default-panic-2h',   'panic_fade',     '恐慌盘2h/50gap',  1, '{"remaining_hours":2,"min_gap":50,"min_yes_price":5}',                    '{now}', '{now}', 'shadow'),
    ('default-early-no',   'early_favorite_no', '早期热门买NO',  1, '{"min_remaining_hours":72,"min_mid_price":20,"max_period_days":8}',       '{now}', '{now}', 'shadow');
"""

# 策略状态：live 推送；shadow 照常算信号并落库、不推送；retired 不评估。
# 规则与各策略的晋级 / 退役条件见 docs/reference/strategy-registry.md
STRATEGY_STAGES = ("live", "shadow", "retired")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _migrate_xmonitor_trade_records(db: aiosqlite.Connection) -> None:
    """Existing DBs keep old CREATE TABLE sql in sqlite_master; add missing columns by live schema."""
    rows = await fetchall(db, "PRAGMA table_info(xmonitor_trade_records)")
    if not rows:
        return
    col_names = {str(r["name"]) for r in rows}
    if "price" not in col_names:
        await db.execute(
            "ALTER TABLE xmonitor_trade_records ADD COLUMN price REAL NOT NULL DEFAULT 0.0",
        )
    if "remain" not in col_names:
        await db.execute(
            "ALTER TABLE xmonitor_trade_records ADD COLUMN remain INTEGER NOT NULL DEFAULT 1",
        )


async def _migrate_historical_posts(db: aiosqlite.Connection) -> None:
    """对账列：last_seen_at（最近一次被接口返回）、missing_since（本该返回却没返回的起始时间）。"""
    rows = await fetchall(db, "PRAGMA table_info(xmonitor_historical_posts)")
    if not rows:
        return
    col_names = {str(r["name"]) for r in rows}
    for col in ("last_seen_at", "missing_since"):
        if col not in col_names:
            await db.execute(f"ALTER TABLE xmonitor_historical_posts ADD COLUMN {col} TEXT")


async def _migrate_settlement_no_defaults(db: aiosqlite.Connection) -> None:
    """结算NO 参数演进（只迁移仍保持默认值的实例，用户改过不动）：
    12h/100gap → 从不触发（结算前 12h 必输区间 NO ≥99.9¢）；
    72h/60gap（2026-07-07 上午的过渡版）→ 回测负期望（节奏快的周 gap60 够得着）；
    现行：gap ≥ max(min_gap, pace_multiple × 节奏外推剩余量)。它比固定 gap 亏得少，
    但 112 期回测与零无差别（线上参数 283/287、+0.12%/笔，胜率下限低于打平线），见
    docs/journal/2026-12-06-backtest-eval-rerun.md；默认实例因此关闭（见下一个迁移）。"""
    new_params = ('{"remaining_hours":72,"min_gap":40,"pace_multiple":2.5,'
                  '"max_no_price":99.5,"remind_interval_minutes":120}')
    for old_params in (
        '{"remaining_hours":12,"min_gap":100,"max_no_price":99.5,"remind_interval_minutes":120}',
        '{"remaining_hours":72,"min_gap":60,"max_no_price":99.5,"remind_interval_minutes":120}',
    ):
        await db.execute(
            "UPDATE xmonitor_strategy_instances SET params = ?, name = ?, updated_at = ? "
            "WHERE id = 'default-settle-12h' AND params = ?",
            (new_params, "结算NO 动态gap", _now_iso(), old_params),
        )


async def _migrate_disable_settlement_no(db: aiosqlite.Connection) -> None:
    """一次性关闭仍是默认参数的结算NO 默认实例（没有正期望的证据，见 docs/archive/settlement-no-retire.md）。

    用户改过参数的实例不动；靠 xmonitor_migrations 保证只跑一次，之后手动打开不会再被关掉。"""
    mid = "2026-12-06-disable-settlement-no"
    if await fetchall(db, "SELECT 1 FROM xmonitor_migrations WHERE id = ?", (mid,)):
        return
    rows = await fetchall(
        db, "SELECT params FROM xmonitor_strategy_instances WHERE id = 'default-settle-12h' AND enabled = 1")
    if rows:
        try:
            is_default = json.loads(rows[0]["params"]) == SETTLEMENT_NO_DEFAULT_PARAMS
        except (TypeError, ValueError):
            is_default = False
        if is_default:
            await db.execute(
                "UPDATE xmonitor_strategy_instances SET enabled = 0, updated_at = ? WHERE id = 'default-settle-12h'",
                (_now_iso(),),
            )
    await db.execute("INSERT INTO xmonitor_migrations (id, applied_at) VALUES (?, ?)", (mid, _now_iso()))


async def _migrate_stage_and_outcome_columns(db: aiosqlite.Connection) -> None:
    """老库补列：策略实例的 stage；提醒的影子标记、方向、入场价与结算结果。幂等。"""
    rows = await fetchall(db, "PRAGMA table_info(xmonitor_strategy_instances)")
    if rows and "stage" not in {str(r["name"]) for r in rows}:
        await db.execute("ALTER TABLE xmonitor_strategy_instances ADD COLUMN stage TEXT NOT NULL DEFAULT 'live'")
    rows = await fetchall(db, "PRAGMA table_info(xmonitor_alerts)")
    if rows:
        col_names = {str(r["name"]) for r in rows}
        for col, decl in (("shadow", "INTEGER NOT NULL DEFAULT 0"), ("side", "TEXT"), ("entry_price", "REAL"),
                          ("outcome", "TEXT"), ("final_count", "INTEGER"), ("settled_at", "TEXT")):
            if col not in col_names:
                await db.execute(f"ALTER TABLE xmonitor_alerts ADD COLUMN {col} {decl}")


async def _migrate_drop_strategy_type_check(db: aiosqlite.Connection) -> None:
    """老库的 strategy_type 带 CHECK 白名单，新增策略类型会插不进去；类型校验已由接口层负责，这里去掉约束。

    SQLite 改不了约束，只能重建表。提醒表以 ON DELETE CASCADE 引用本表，
    所以必须先关外键再 DROP，否则历史提醒会被级联删掉。幂等。"""
    rows = await fetchall(
        db, "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'xmonitor_strategy_instances'")
    if not rows or "CHECK(strategy_type" not in str(rows[0]["sql"]):
        return
    cols = "id, strategy_type, name, enabled, params, created_at, updated_at, stage"
    await db.commit()
    await db.execute("PRAGMA foreign_keys=OFF")
    try:
        await db.executescript(f"""
            BEGIN;
            CREATE TABLE xmonitor_strategy_instances_new (
                id             TEXT PRIMARY KEY,
                strategy_type  TEXT NOT NULL,
                name           TEXT NOT NULL,
                enabled        INTEGER NOT NULL DEFAULT 1,
                params         TEXT NOT NULL DEFAULT '{{}}',
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL,
                stage          TEXT NOT NULL DEFAULT 'live'
            );
            INSERT INTO xmonitor_strategy_instances_new ({cols}) SELECT {cols} FROM xmonitor_strategy_instances;
            DROP TABLE xmonitor_strategy_instances;
            ALTER TABLE xmonitor_strategy_instances_new RENAME TO xmonitor_strategy_instances;
            COMMIT;
        """)
    finally:
        await db.execute("PRAGMA foreign_keys=ON")


async def _migrate_default_stages(db: aiosqlite.Connection) -> None:
    """一次性把没有正期望证据的默认实例转成影子（不推送，只记战绩）。

    只动参数仍是默认值的实例，用户改过参数的不动。结算NO 顺带打开——影子不推送，打开只是让它开始记录。
    靠 xmonitor_migrations 保证只跑一次，之后用户手动改的状态不会被覆盖。"""
    mid = "2026-12-06-default-stages"
    if await fetchall(db, "SELECT 1 FROM xmonitor_migrations WHERE id = ?", (mid,)):
        return
    now = _now_iso()
    defaults = {
        "default-tail-99": {"min_yes_price": 99},
        "default-panic-2h": {"remaining_hours": 2, "min_gap": 50, "min_yes_price": 5},
        "default-settle-12h": SETTLEMENT_NO_DEFAULT_PARAMS,
    }
    for sid, default_params in defaults.items():
        rows = await fetchall(db, "SELECT params FROM xmonitor_strategy_instances WHERE id = ?", (sid,))
        if not rows:
            continue
        try:
            is_default = json.loads(rows[0]["params"]) == default_params
        except (TypeError, ValueError):
            is_default = False
        if not is_default:
            continue
        await db.execute(
            "UPDATE xmonitor_strategy_instances SET stage = 'shadow', updated_at = ? WHERE id = ?", (now, sid))
        if sid == "default-settle-12h":
            await db.execute("UPDATE xmonitor_strategy_instances SET enabled = 1 WHERE id = ?", (sid,))
    await db.execute("INSERT INTO xmonitor_migrations (id, applied_at) VALUES (?, ?)", (mid, now))


async def init_xmonitor_db():
    db = await get_db()
    try:
        await db.executescript(XMONITOR_SCHEMA)
        await db.executescript(MIGRATIONS_SCHEMA)
        # 补列要在种子之前：种子语句写了 stage 列
        await _migrate_stage_and_outcome_columns(db)
        await _migrate_drop_strategy_type_check(db)
        seed = SEED_STRATEGIES.replace("{now}", _now_iso())
        await db.executescript(seed)
        await _migrate_xmonitor_trade_records(db)
        await _migrate_historical_posts(db)
        await _migrate_settlement_no_defaults(db)
        await _migrate_disable_settlement_no(db)
        await _migrate_default_stages(db)
        await db.commit()
    finally:
        await db.close()


# ── Strategy CRUD ─────────────────────────────────────────

async def list_strategies(db: aiosqlite.Connection) -> list[dict]:
    rows = await fetchall(
        db,
        "SELECT * FROM xmonitor_strategy_instances ORDER BY created_at",
    )
    return [_row_to_strategy(r) for r in rows]


async def get_strategy(db: aiosqlite.Connection, sid: str) -> dict | None:
    rows = await fetchall(
        db,
        "SELECT * FROM xmonitor_strategy_instances WHERE id = ?",
        (sid,),
    )
    return _row_to_strategy(rows[0]) if rows else None


async def create_strategy(db: aiosqlite.Connection, strategy_type: str, name: str, enabled: bool, params: dict,
                          stage: str = "shadow") -> dict:
    sid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT INTO xmonitor_strategy_instances (id, strategy_type, name, enabled, params, created_at, updated_at, stage) VALUES (?,?,?,?,?,?,?,?)",
        (sid, strategy_type, name, 1 if enabled else 0, json.dumps(params), now, now, stage),
    )
    await db.commit()
    return {"id": sid, "strategy_type": strategy_type, "name": name, "enabled": enabled, "params": params, "created_at": now, "updated_at": now, "stage": stage}


async def update_strategy(db: aiosqlite.Connection, sid: str, name: str | None, enabled: bool | None, params: dict | None,
                          stage: str | None = None) -> dict | None:
    existing = await get_strategy(db, sid)
    if not existing:
        return None
    sets, vals = [], []
    if name is not None:
        sets.append("name = ?")
        vals.append(name)
    if enabled is not None:
        sets.append("enabled = ?")
        vals.append(1 if enabled else 0)
    if params is not None:
        sets.append("params = ?")
        vals.append(json.dumps(params))
    if stage is not None:
        sets.append("stage = ?")
        vals.append(stage)
    if not sets:
        return existing
    now = _now_iso()
    sets.append("updated_at = ?")
    vals.append(now)
    vals.append(sid)
    await db.execute(f"UPDATE xmonitor_strategy_instances SET {', '.join(sets)} WHERE id = ?", tuple(vals))
    await db.commit()
    return await get_strategy(db, sid)


async def delete_strategy(db: aiosqlite.Connection, sid: str) -> bool:
    rows = await fetchall(db, "SELECT id FROM xmonitor_strategy_instances WHERE id = ?", (sid,))
    if not rows:
        return False
    await db.execute("DELETE FROM xmonitor_strategy_instances WHERE id = ?", (sid,))
    await db.commit()
    return True


def _row_to_strategy(r: aiosqlite.Row) -> dict:
    return {
        "id": r["id"],
        "strategy_type": r["strategy_type"],
        "name": r["name"],
        "enabled": bool(r["enabled"]),
        "params": json.loads(r["params"]) if r["params"] else {},
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "stage": r["stage"],
    }


# ── Trackings ─────────────────────────────────────────────

async def upsert_tracking(
    db: aiosqlite.Connection,
    tracking_id: str,
    title: str,
    start_date: str,
    end_date: str,
    market_link: str | None,
    is_active: bool
) -> None:
    now = _now_iso()
    await db.execute(
        """INSERT INTO xmonitor_trackings (id, title, start_date, end_date, market_link, is_active, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            title=excluded.title,
            start_date=excluded.start_date,
            end_date=excluded.end_date,
            market_link=excluded.market_link,
            is_active=excluded.is_active,
            updated_at=excluded.updated_at
        """,
        (tracking_id, title, start_date, end_date, market_link, 1 if is_active else 0, now),
    )
    await db.commit()

async def get_historical_trackings(db: aiosqlite.Connection) -> list[dict]:
    # Only return trackings that have fired alerts (INNER JOIN)
    # They can be grouped by tracking id to avoid duplicates
    sql = """
        SELECT t.*
        FROM xmonitor_trackings t
        INNER JOIN xmonitor_alerts a ON t.id = a.tracking_id
        GROUP BY t.id
        ORDER BY t.start_date DESC
    """
    rows = await fetchall(db, sql)
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "startDate": r["start_date"],
            "endDate": r["end_date"],
            "marketLink": r["market_link"],
            "isActive": bool(r["is_active"]),
        } for r in rows
    ]

# ── Alert Queries ─────────────────────────────────────────

async def create_alert(
    db: aiosqlite.Connection,
    strategy_instance_id: str,
    strategy_type: str,
    tracking_id: str,
    message: str,
    trigger_data: dict,
    bracket: str | None = None,
    polymarket_url: str = "",
    push_sent: bool = False,
    shadow: bool = False,
    side: str | None = None,
    entry_price: float | None = None,
) -> dict:
    aid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        """INSERT INTO xmonitor_alerts
        (id, strategy_instance_id, strategy_type, tracking_id, bracket, trigger_data, message, polymarket_url, created_at, push_sent,
         shadow, side, entry_price)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (aid, strategy_instance_id, strategy_type, tracking_id, bracket, json.dumps(trigger_data), message, polymarket_url, now,
         1 if push_sent else 0, 1 if shadow else 0, side, entry_price),
    )
    await db.commit()
    return {"id": aid, "strategy_instance_id": strategy_instance_id, "strategy_type": strategy_type, "tracking_id": tracking_id, "bracket": bracket, "trigger_data": trigger_data, "message": message, "polymarket_url": polymarket_url, "feedback": None, "feedback_note": None, "created_at": now, "feedback_at": None, "push_sent": push_sent,
            "shadow": shadow, "side": side, "entry_price": entry_price, "outcome": None, "final_count": None, "settled_at": None}


async def list_unsettled_trackings(db: aiosqlite.Connection) -> list[dict]:
    """还有未结算信号（带方向、无结果）的周期及其结束时间。"""
    rows = await fetchall(
        db,
        """SELECT a.tracking_id AS tracking_id, t.end_date AS end_date
        FROM xmonitor_alerts a JOIN xmonitor_trackings t ON t.id = a.tracking_id
        WHERE a.side IS NOT NULL AND a.outcome IS NULL
        GROUP BY a.tracking_id""",
    )
    return [{"tracking_id": r["tracking_id"], "end_date": r["end_date"]} for r in rows]


async def settle_tracking_alerts(db: aiosqlite.Connection, tracking_id: str, final_count: int) -> int:
    """用最终条数给该周期所有未结算信号记输赢，返回记了几条。"""
    from app.xmonitor.track_record import settle_outcome

    rows = await fetchall(
        db,
        "SELECT id, bracket, side FROM xmonitor_alerts WHERE tracking_id = ? AND side IS NOT NULL AND outcome IS NULL",
        (tracking_id,),
    )
    now = _now_iso()
    n = 0
    for r in rows:
        outcome = settle_outcome(r["bracket"], r["side"], final_count)
        if outcome is None:
            continue
        await db.execute(
            "UPDATE xmonitor_alerts SET outcome = ?, final_count = ?, settled_at = ? WHERE id = ?",
            (outcome, final_count, now, r["id"]),
        )
        n += 1
    await db.commit()
    return n


async def get_track_record(db: aiosqlite.Connection) -> list[dict]:
    """每个策略实例的信号战绩（在用与影子都算）。"""
    from app.xmonitor.track_record import summarize_track_record

    rows = await fetchall(
        db,
        """SELECT strategy_instance_id, tracking_id, bracket, side, entry_price, outcome, created_at
        FROM xmonitor_alerts WHERE side IS NOT NULL""",
    )
    return summarize_track_record([dict(r) for r in rows])


async def get_alert_throttle_rows(db: aiosqlite.Connection) -> list[dict]:
    """每个 (策略实例, 周期, 区间) 最近一条提醒的时间与条数，重启后灌回节流表用。"""
    rows = await fetchall(
        db,
        """SELECT strategy_instance_id, strategy_type, tracking_id, bracket,
                  MAX(created_at) AS last_alert_at, COUNT(*) AS alert_count
        FROM xmonitor_alerts
        GROUP BY strategy_instance_id, strategy_type, tracking_id, bracket""",
    )
    return [
        {
            "strategy_instance_id": r["strategy_instance_id"],
            "strategy_type": r["strategy_type"],
            "tracking_id": r["tracking_id"],
            "bracket": r["bracket"],
            "last_alert_at": r["last_alert_at"],
            "alert_count": r["alert_count"],
        }
        for r in rows
    ]


async def list_alerts(db: aiosqlite.Connection, strategy_type: str | None = None, limit: int = 50, offset: int = 0,
                      shadow: bool | None = False) -> list[dict]:
    """shadow=False 只要推送过的提醒（默认），True 只要影子信号，None 全部。"""
    sql = "SELECT * FROM xmonitor_alerts"
    params: list = []
    conds: list[str] = []
    if strategy_type:
        conds.append("strategy_type = ?")
        params.append(strategy_type)
    if shadow is not None:
        conds.append("shadow = ?")
        params.append(1 if shadow else 0)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = await fetchall(db, sql, tuple(params))
    return [_row_to_alert(r) for r in rows]


async def update_alert_feedback(db: aiosqlite.Connection, aid: str, feedback: str, note: str | None) -> dict | None:
    rows = await fetchall(db, "SELECT * FROM xmonitor_alerts WHERE id = ?", (aid,))
    if not rows:
        return None
    now = _now_iso()
    await db.execute(
        "UPDATE xmonitor_alerts SET feedback = ?, feedback_note = ?, feedback_at = ? WHERE id = ?",
        (feedback, note, now, aid),
    )
    await db.commit()
    rows = await fetchall(db, "SELECT * FROM xmonitor_alerts WHERE id = ?", (aid,))
    return _row_to_alert(rows[0])


def _row_to_alert(r: aiosqlite.Row) -> dict:
    return {
        "id": r["id"],
        "strategy_instance_id": r["strategy_instance_id"],
        "strategy_type": r["strategy_type"],
        "tracking_id": r["tracking_id"],
        "bracket": r["bracket"],
        "trigger_data": json.loads(r["trigger_data"]) if r["trigger_data"] else {},
        "message": r["message"],
        "polymarket_url": r["polymarket_url"],
        "feedback": r["feedback"],
        "feedback_note": r["feedback_note"],
        "created_at": r["created_at"],
        "feedback_at": r["feedback_at"],
        "push_sent": bool(r["push_sent"]),
        "shadow": bool(r["shadow"]),
        "side": r["side"],
        "entry_price": r["entry_price"],
        "outcome": r["outcome"],
        "final_count": r["final_count"],
        "settled_at": r["settled_at"],
    }


# ── Push Subscription ────────────────────────────────────

async def save_push_subscription(db: aiosqlite.Connection, endpoint: str, p256dh: str, auth: str) -> dict:
    sid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT OR REPLACE INTO xmonitor_push_subscriptions (id, endpoint, p256dh, auth, created_at) VALUES (?,?,?,?,?)",
        (sid, endpoint, p256dh, auth, now),
    )
    await db.commit()
    return {"id": sid, "endpoint": endpoint, "p256dh": p256dh, "auth": auth, "created_at": now}


async def delete_push_subscription(db: aiosqlite.Connection, endpoint: str) -> bool:
    rows = await fetchall(db, "SELECT id FROM xmonitor_push_subscriptions WHERE endpoint = ?", (endpoint,))
    if not rows:
        return False
    await db.execute("DELETE FROM xmonitor_push_subscriptions WHERE endpoint = ?", (endpoint,))
    await db.commit()
    return True


async def list_push_subscriptions(db: aiosqlite.Connection) -> list[dict]:
    rows = await fetchall(db, "SELECT * FROM xmonitor_push_subscriptions")
    return [{"id": r["id"], "endpoint": r["endpoint"], "p256dh": r["p256dh"], "auth": r["auth"], "created_at": r["created_at"]} for r in rows]
async def save_historical_posts(db: aiosqlite.Connection, posts: list[dict]) -> int:
    """Save a list of posts to the historical posts table. Returns count of new/updated rows."""
    count = 0
    for p in posts:
        pid = p.get("id")
        user_id = p.get("userId", "")
        platform_id = p.get("platformId", "")
        content = p.get("content", "")
        created_at = p.get("createdAt", "")
        imported_at = p.get("importedAt", _now_iso())
        metrics = json.dumps(p.get("metrics")) if p.get("metrics") else None
        
        if not pid:
            continue
        
        await db.execute(
            """INSERT INTO xmonitor_historical_posts 
               (id, user_id, platform_id, content, created_at, imported_at, metrics, raw_data)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                   user_id=excluded.user_id,
                   platform_id=excluded.platform_id,
                   content=excluded.content,
                   created_at=excluded.created_at,
                   imported_at=excluded.imported_at,
                   metrics=excluded.metrics,
                   raw_data=excluded.raw_data
            """,
            (pid, user_id, platform_id, content, created_at, imported_at, metrics, json.dumps(p)),
        )
        count += 1
    await db.commit()
    return count


async def get_latest_historical_post_at(db: aiosqlite.Connection) -> datetime | None:
    """库里最新一条推的时间（沉默时长的兜底来源）。"""
    rows = await fetchall(db, "SELECT MAX(created_at) AS latest FROM xmonitor_historical_posts")
    latest = rows[0]["latest"] if rows else None
    if not latest:
        return None
    dt = datetime.fromisoformat(str(latest).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def get_recent_daily_post_rate(db: aiosqlite.Connection, now: datetime, days: int = 7) -> float:
    """账号最近 days 天的日均发推数（计数落后守卫的节奏基线）。库里没有数据时返回 0。"""
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    rows = await fetchall(
        db, "SELECT COUNT(*) AS n FROM xmonitor_historical_posts WHERE created_at >= ?", (since,))
    return (rows[0]["n"] if rows else 0) / days


async def reconcile_posts_window(
    db: aiosqlite.Connection,
    start_date: str,
    end_date: str,
    seen_ids: list[str],
    mark_missing: bool,
    now: str | None = None,
) -> int:
    """推文对账：本轮返回的推刷新 last_seen_at 并清空 missing_since；
    mark_missing 时，窗口内库里有但本轮没返回的推记 missing_since（已记过的不改时间）。
    返回本轮新标记缺失的条数。"""
    now = now or _now_iso()
    # 用 json_each 传 id 列表，避开 SQLite 绑定变量个数上限
    ids_json = json.dumps(seen_ids)
    await db.execute(
        "UPDATE xmonitor_historical_posts SET last_seen_at = ?, missing_since = NULL "
        "WHERE id IN (SELECT value FROM json_each(?))",
        (now, ids_json),
    )
    marked = 0
    if mark_missing:
        cur = await db.execute(
            "UPDATE xmonitor_historical_posts SET missing_since = ? "
            "WHERE created_at >= ? AND created_at <= ? AND missing_since IS NULL "
            "AND id NOT IN (SELECT value FROM json_each(?))",
            (now, start_date, end_date, ids_json),
        )
        marked = cur.rowcount or 0
    await db.commit()
    return marked


async def get_historical_posts(
    db: aiosqlite.Connection,
    limit: int = 50,
    offset: int = 0,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[dict]:
    where_parts: list[str] = []
    params: list = []
    if start_date:
        where_parts.append("created_at >= ?")
        params.append(start_date)
    if end_date:
        where_parts.append("created_at < ?")
        params.append(end_date)
        
    where_clause = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
    
    sql = f"""
        SELECT *
        FROM xmonitor_historical_posts
        {where_clause}
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    """
    params.extend([limit, offset])
    rows = await fetchall(db, sql, tuple(params))
    
    return [
        {
            "id": r["id"],
            "userId": r["user_id"],
            "platformId": r["platform_id"],
            "content": r["content"],
            "createdAt": r["created_at"],
            "importedAt": r["imported_at"],
            "metrics": json.loads(r["metrics"]) if r["metrics"] else None,
            "rawData": json.loads(r["raw_data"]) if r["raw_data"] else None,
            "lastSeenAt": r["last_seen_at"],
            "missingSince": r["missing_since"],
        } for r in rows
    ]


# ── Notes CRUD ────────────────────────────────────────────

async def list_notes(db: aiosqlite.Connection) -> list[dict]:
    rows = await fetchall(db, "SELECT * FROM xmonitor_notes ORDER BY updated_at DESC")
    return [_row_to_note(r) for r in rows]


async def get_note(db: aiosqlite.Connection, note_id: str) -> dict | None:
    rows = await fetchall(db, "SELECT * FROM xmonitor_notes WHERE id = ?", (note_id,))
    return _row_to_note(rows[0]) if rows else None


async def create_note(db: aiosqlite.Connection, title: str, content: str) -> dict:
    nid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT INTO xmonitor_notes (id, title, content, created_at, updated_at) VALUES (?,?,?,?,?)",
        (nid, title, content, now, now),
    )
    await db.commit()
    return {"id": nid, "title": title, "content": content, "created_at": now, "updated_at": now}


async def update_note(db: aiosqlite.Connection, note_id: str, title: str | None, content: str | None) -> dict | None:
    existing = await get_note(db, note_id)
    if not existing:
        return None
    sets, vals = [], []
    if title is not None:
        sets.append("title = ?")
        vals.append(title)
    if content is not None:
        sets.append("content = ?")
        vals.append(content)
    if not sets:
        return existing
    now = _now_iso()
    sets.append("updated_at = ?")
    vals.append(now)
    vals.append(note_id)
    await db.execute(f"UPDATE xmonitor_notes SET {', '.join(sets)} WHERE id = ?", tuple(vals))
    await db.commit()
    return await get_note(db, note_id)


async def delete_note(db: aiosqlite.Connection, note_id: str) -> bool:
    rows = await fetchall(db, "SELECT id FROM xmonitor_notes WHERE id = ?", (note_id,))
    if not rows:
        return False
    await db.execute("DELETE FROM xmonitor_notes WHERE id = ?", (note_id,))
    await db.commit()
    return True


def _row_to_note(r: aiosqlite.Row) -> dict:
    return {
        "id": r["id"],
        "title": r["title"],
        "content": r["content"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


async def get_post_activity_matrix(
    db: aiosqlite.Connection,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict:
    """Return a 7×24 matrix of post counts by day-of-week × hour.

    Rows: 0=Mon … 6=Sun.  Columns: 0–23 hours.
    SQLite strftime('%w') yields 0=Sun, so we remap.
    Also returns minute_matrix 7×24×12 (5-minute buckets per cell) and minute_buckets (24×12 sum over days).
    """
    where_parts: list[str] = []
    params: list[str] = []
    if start_date:
        where_parts.append("created_at >= ?")
        params.append(start_date)
    if end_date:
        where_parts.append("created_at < ?")
        params.append(end_date)

    where_clause = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""

    sql = f"""
        SELECT
            CAST(strftime('%w', created_at) AS INTEGER) AS dow,
            CAST(strftime('%H', created_at) AS INTEGER) AS hour,
            COUNT(*) AS cnt
        FROM xmonitor_historical_posts
        {where_clause}
        GROUP BY dow, hour
    """
    rows = await fetchall(db, sql, tuple(params))

    # Build 7×24 matrix (Mon=0 … Sun=6)
    matrix = [[0] * 24 for _ in range(7)]
    sqlite_to_monday = {0: 6, 1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5}

    for r in rows:
        mapped_dow = sqlite_to_monday[r["dow"]]
        matrix[mapped_dow][r["hour"]] = r["cnt"]

    day_totals = [sum(row) for row in matrix]
    hour_totals = [sum(matrix[d][h] for d in range(7)) for h in range(24)]
    total_posts = sum(day_totals)

    # 5-minute buckets: 7×24×12 (day × hour × bucket) + aggregated 24×12 for hourly chart
    matrix_bucket_sql = f"""
        SELECT
            CAST(strftime('%w', created_at) AS INTEGER) AS dow,
            CAST(strftime('%H', created_at) AS INTEGER) AS hour,
            CAST(strftime('%M', created_at) AS INTEGER) / 5 AS bucket,
            COUNT(*) AS cnt
        FROM xmonitor_historical_posts
        {where_clause}
        GROUP BY dow, hour, bucket
    """
    matrix_bucket_rows = await fetchall(db, matrix_bucket_sql, tuple(params))
    minute_matrix: list[list[list[int]]] = [[[0] * 12 for _ in range(24)] for _ in range(7)]
    for r in matrix_bucket_rows:
        mapped_dow = sqlite_to_monday[r["dow"]]
        minute_matrix[mapped_dow][r["hour"]][r["bucket"]] = r["cnt"]

    minute_buckets: list[list[int]] = [[0] * 12 for _ in range(24)]
    for d in range(7):
        for h in range(24):
            for b in range(12):
                minute_buckets[h][b] += minute_matrix[d][h][b]

    return {
        "total_posts": total_posts,
        "matrix": matrix,
        "day_totals": day_totals,
        "hour_totals": hour_totals,
        "minute_buckets": minute_buckets,
        "minute_matrix": minute_matrix,
    }


# ── Trade Tags CRUD ───────────────────────────────────────

async def list_trade_tags(db: aiosqlite.Connection) -> list[dict]:
    rows = await fetchall(db, "SELECT * FROM xmonitor_trade_tags ORDER BY created_at")
    return [{"id": r["id"], "name": r["name"], "color": r["color"], "created_at": r["created_at"]} for r in rows]


async def create_trade_tag(db: aiosqlite.Connection, name: str, color: str) -> dict:
    tid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT INTO xmonitor_trade_tags (id, name, color, created_at) VALUES (?,?,?,?)",
        (tid, name, color, now),
    )
    await db.commit()
    return {"id": tid, "name": name, "color": color, "created_at": now}


async def update_trade_tag(db: aiosqlite.Connection, tag_id: str, name: str | None, color: str | None) -> dict | None:
    rows = await fetchall(db, "SELECT * FROM xmonitor_trade_tags WHERE id = ?", (tag_id,))
    if not rows:
        return None
    sets, vals = [], []
    if name is not None:
        sets.append("name = ?")
        vals.append(name)
    if color is not None:
        sets.append("color = ?")
        vals.append(color)
    if not sets:
        r = rows[0]
        return {"id": r["id"], "name": r["name"], "color": r["color"], "created_at": r["created_at"]}
    vals.append(tag_id)
    await db.execute(f"UPDATE xmonitor_trade_tags SET {', '.join(sets)} WHERE id = ?", tuple(vals))
    await db.commit()
    updated = await fetchall(db, "SELECT * FROM xmonitor_trade_tags WHERE id = ?", (tag_id,))
    r = updated[0]
    return {"id": r["id"], "name": r["name"], "color": r["color"], "created_at": r["created_at"]}


async def delete_trade_tag(db: aiosqlite.Connection, tag_id: str) -> bool:
    rows = await fetchall(db, "SELECT id FROM xmonitor_trade_tags WHERE id = ?", (tag_id,))
    if not rows:
        return False
    await db.execute("DELETE FROM xmonitor_trade_record_tags WHERE tag_id = ?", (tag_id,))
    await db.execute("DELETE FROM xmonitor_trade_tags WHERE id = ?", (tag_id,))
    await db.commit()
    return True


# ── Trade Records CRUD ────────────────────────────────────

async def _get_tags_for_record(db: aiosqlite.Connection, record_id: str) -> list[dict]:
    """获取某条记录关联的所有标签。"""
    sql = """
        SELECT t.id, t.name, t.color, t.created_at
        FROM xmonitor_trade_tags t
        INNER JOIN xmonitor_trade_record_tags rt ON t.id = rt.tag_id
        WHERE rt.record_id = ?
        ORDER BY t.created_at
    """
    rows = await fetchall(db, sql, (record_id,))
    return [{"id": r["id"], "name": r["name"], "color": r["color"], "created_at": r["created_at"]} for r in rows]


async def _set_record_tags(db: aiosqlite.Connection, record_id: str, tag_ids: list[str]) -> None:
    """重新设置记录的标签关联。"""
    await db.execute("DELETE FROM xmonitor_trade_record_tags WHERE record_id = ?", (record_id,))
    for tid in tag_ids:
        await db.execute(
            "INSERT OR IGNORE INTO xmonitor_trade_record_tags (record_id, tag_id) VALUES (?,?)",
            (record_id, tid),
        )


async def _row_to_trade_record(db: aiosqlite.Connection, r: aiosqlite.Row) -> dict:
    tags = await _get_tags_for_record(db, r["id"])
    return {
        "id": r["id"],
        "remaining_time": r["remaining_time"],
        "amount": r["amount"],
        "price": r["price"],
        "remain": int(r["remain"] if r["remain"] is not None else 1),
        "tags": tags,
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


async def list_trade_records(db: aiosqlite.Connection, tag_id: str | None = None) -> list[dict]:
    if tag_id:
        sql = """
            SELECT r.*
            FROM xmonitor_trade_records r
            INNER JOIN xmonitor_trade_record_tags rt ON r.id = rt.record_id
            WHERE rt.tag_id = ?
            ORDER BY r.created_at DESC
        """
        rows = await fetchall(db, sql, (tag_id,))
    else:
        rows = await fetchall(db, "SELECT * FROM xmonitor_trade_records ORDER BY created_at DESC")
    results = []
    for r in rows:
        results.append(await _row_to_trade_record(db, r))
    return results


async def create_trade_record(
    db: aiosqlite.Connection,
    tag_ids: list[str],
    remaining_time: str,
    amount: float,
    price: float = 0.0,
    remain: int = 1,
) -> dict:
    rid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT INTO xmonitor_trade_records (id, remaining_time, amount, price, remain, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (rid, remaining_time, amount, price, remain, now, now),
    )
    await _set_record_tags(db, rid, tag_ids)
    await db.commit()
    rows = await fetchall(db, "SELECT * FROM xmonitor_trade_records WHERE id = ?", (rid,))
    return await _row_to_trade_record(db, rows[0])


async def update_trade_record(
    db: aiosqlite.Connection,
    record_id: str,
    tag_ids: list[str] | None,
    remaining_time: str | None,
    amount: float | None,
    price: float | None = None,
    remain: int | None = None,
) -> dict | None:
    rows = await fetchall(db, "SELECT * FROM xmonitor_trade_records WHERE id = ?", (record_id,))
    if not rows:
        return None
    sets, vals = [], []
    if remaining_time is not None:
        sets.append("remaining_time = ?")
        vals.append(remaining_time)
    if amount is not None:
        sets.append("amount = ?")
        vals.append(amount)
    if price is not None:
        sets.append("price = ?")
        vals.append(price)
    if remain is not None:
        sets.append("remain = ?")
        vals.append(remain)
    now = _now_iso()
    sets.append("updated_at = ?")
    vals.append(now)
    vals.append(record_id)
    await db.execute(f"UPDATE xmonitor_trade_records SET {', '.join(sets)} WHERE id = ?", tuple(vals))
    if tag_ids is not None:
        await _set_record_tags(db, record_id, tag_ids)
    await db.commit()
    updated = await fetchall(db, "SELECT * FROM xmonitor_trade_records WHERE id = ?", (record_id,))
    return await _row_to_trade_record(db, updated[0])


async def delete_trade_record(db: aiosqlite.Connection, record_id: str) -> bool:
    rows = await fetchall(db, "SELECT id FROM xmonitor_trade_records WHERE id = ?", (record_id,))
    if not rows:
        return False
    await db.execute("DELETE FROM xmonitor_trade_record_tags WHERE record_id = ?", (record_id,))
    await db.execute("DELETE FROM xmonitor_trade_records WHERE id = ?", (record_id,))
    await db.commit()
    return True
