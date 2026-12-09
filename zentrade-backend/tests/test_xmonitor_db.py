from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from app.database import get_db
from app.xmonitor.database import (
    create_alert,
    get_alert_throttle_rows,
    get_latest_historical_post_at,
    get_recent_daily_post_rate,
    init_xmonitor_db,
    reconcile_posts_window,
    save_historical_posts,
)
from app.xmonitor.strategy import StrategyEngine, ThrottleKey
from conftest import run

OLD_POSTS_TABLE = """
CREATE TABLE xmonitor_historical_posts (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, platform_id TEXT NOT NULL, content TEXT NOT NULL,
    created_at TEXT NOT NULL, imported_at TEXT NOT NULL, metrics TEXT, raw_data TEXT NOT NULL
);
INSERT INTO xmonitor_historical_posts VALUES ('p0','u','x','old','2026-11-01T00:00:00.000Z','i',NULL,'{}');
"""


def _post(pid: str, created: str) -> dict:
    return {"id": pid, "userId": "u", "platformId": pid, "content": pid, "createdAt": created}


def test_historical_posts_migration_idempotent(tmp_db):
    con = sqlite3.connect(tmp_db)
    con.executescript(OLD_POSTS_TABLE)
    con.close()
    run(init_xmonitor_db())
    run(init_xmonitor_db())
    con = sqlite3.connect(tmp_db)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(xmonitor_historical_posts)")]
        assert cols.count("last_seen_at") == 1 and cols.count("missing_since") == 1
        assert con.execute("SELECT content FROM xmonitor_historical_posts").fetchone()[0] == "old"
    finally:
        con.close()


def test_reconcile_marks_and_clears_missing(tmp_db):
    run(init_xmonitor_db())
    start, end = "2026-12-04T17:00:00.000Z", "2026-12-11T16:59:59.000Z"

    async def _go():
        db = await get_db()
        try:
            await save_historical_posts(db, [
                _post("a", "2026-12-05T01:00:00.000Z"),
                _post("b", "2026-12-05T02:00:00.000Z"),
                _post("outside", "2026-12-01T00:00:00.000Z"),
            ])
            # 不允许标记时只刷新 last_seen
            assert await reconcile_posts_window(db, start, end, ["a"], mark_missing=False, now="T1") == 0
            # b 没返回 → 缺失；窗口外的不动
            assert await reconcile_posts_window(db, start, end, ["a"], mark_missing=True, now="T2") == 1
            # 已标记的不改时间
            assert await reconcile_posts_window(db, start, end, ["a"], mark_missing=True, now="T3") == 0
            rows1 = {r[0]: (r[1], r[2]) for r in await (await db.execute(
                "SELECT id, last_seen_at, missing_since FROM xmonitor_historical_posts")).fetchall()}
            # b 重新出现 → 清空
            await reconcile_posts_window(db, start, end, ["a", "b"], mark_missing=True, now="T4")
            rows2 = {r[0]: (r[1], r[2]) for r in await (await db.execute(
                "SELECT id, last_seen_at, missing_since FROM xmonitor_historical_posts")).fetchall()}
            return rows1, rows2
        finally:
            await db.close()

    rows1, rows2 = run(_go())
    assert rows1["a"] == ("T3", None)
    assert rows1["b"] == (None, "T2")
    assert rows1["outside"] == (None, None)
    assert rows2["b"] == ("T4", None)


def test_latest_historical_post_at(tmp_db):
    run(init_xmonitor_db())

    async def _go():
        db = await get_db()
        try:
            empty = await get_latest_historical_post_at(db)
            await save_historical_posts(db, [_post("a", "2026-12-05T01:00:00.000Z"),
                                             _post("b", "2026-12-05T23:58:07.000Z")])
            return empty, await get_latest_historical_post_at(db)
        finally:
            await db.close()

    empty, latest = run(_go())
    assert empty is None
    assert latest == datetime(2026, 12, 5, 23, 58, 7, tzinfo=timezone.utc)


def test_throttle_rows_round_trip_into_engine(tmp_db):
    run(init_xmonitor_db())

    async def _go():
        db = await get_db()
        try:
            for bracket in ("200-219", "220-239"):
                await create_alert(db, "default-panic-2h", "panic_fade", "t1", "m", {}, bracket=bracket)
            await create_alert(db, "default-tail-99", "tail_sweep", "t1", "m", {}, bracket="100-119")
            await create_alert(db, "default-tail-99", "tail_sweep", "t1", "m", {}, bracket="100-119")
            return await get_alert_throttle_rows(db)
        finally:
            await db.close()

    rows = run(_go())
    eng = StrategyEngine()
    assert eng.seed_throttles(rows) == 2
    assert eng._throttles[ThrottleKey("default-panic-2h", "t1", None)].alert_count == 2
    assert eng._throttles[ThrottleKey("default-tail-99", "t1", "100-119")].alert_count == 2
    assert not eng._should_fire(ThrottleKey("default-tail-99", "t1", "100-119"), None)


# ── 结算NO 默认实例下线迁移 ───────────────────────────────

SETTLE_DEFAULT = ('{"remaining_hours":72,"min_gap":40,"pace_multiple":2.5,'
                  '"max_no_price":99.5,"remind_interval_minutes":120}')


def _old_db_with_settle(path: str, params: str) -> None:
    """模拟迁移前的旧库：默认实例开着，还没有 xmonitor_migrations 表。"""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE xmonitor_strategy_instances (
            id TEXT PRIMARY KEY, strategy_type TEXT NOT NULL, name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, params TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
    """)
    con.execute("INSERT INTO xmonitor_strategy_instances VALUES "
                "('default-settle-12h','settlement_no','结算NO 动态gap',1,?,'t','t')", (params,))
    con.commit()
    con.close()


def _settle_state(path: str) -> tuple:
    """(enabled, stage)：推送只在 enabled=1 且 stage='live' 时发生。"""
    con = sqlite3.connect(path)
    try:
        return con.execute(
            "SELECT enabled, stage FROM xmonitor_strategy_instances WHERE id='default-settle-12h'").fetchone()
    finally:
        con.close()


def test_default_stages_on_fresh_db(tmp_db):
    run(init_xmonitor_db())
    con = sqlite3.connect(tmp_db)
    try:
        stages = dict(con.execute("SELECT id, stage FROM xmonitor_strategy_instances"))
    finally:
        con.close()
    assert stages == {"default-silent-6h": "live", "default-tail-99": "shadow",
                      "default-settle-12h": "shadow", "default-panic-2h": "shadow",
                      "default-early-no": "shadow"}
    assert _settle_state(tmp_db) == (1, "shadow")


def test_settlement_no_default_instance_moves_to_shadow_once(tmp_db):
    _old_db_with_settle(tmp_db, SETTLE_DEFAULT)
    run(init_xmonitor_db())
    run(init_xmonitor_db())  # 幂等
    assert _settle_state(tmp_db) == (1, "shadow")


def test_settlement_no_customized_instance_untouched(tmp_db):
    _old_db_with_settle(tmp_db, SETTLE_DEFAULT.replace('"pace_multiple":2.5', '"pace_multiple":3'))
    run(init_xmonitor_db())
    assert _settle_state(tmp_db) == (1, "live")


def test_manual_stage_change_survives_restart(tmp_db):
    _old_db_with_settle(tmp_db, SETTLE_DEFAULT)
    run(init_xmonitor_db())
    con = sqlite3.connect(tmp_db)
    con.execute("UPDATE xmonitor_strategy_instances SET stage = 'live' WHERE id='default-settle-12h'")
    con.commit()
    con.close()
    run(init_xmonitor_db())
    assert _settle_state(tmp_db) == (1, "live")


# ── 影子信号与结算 ────────────────────────────────────────

def test_shadow_alerts_hidden_by_default_and_settled(tmp_db):
    from app.xmonitor.database import (get_track_record, list_alerts, list_unsettled_trackings,
                                       settle_tracking_alerts, upsert_tracking)

    run(init_xmonitor_db())

    async def _go():
        db = await get_db()
        try:
            await upsert_tracking(db, "t1", "w", "2026-12-01T17:00:00.000Z", "2026-12-08T17:00:00.000Z", None, True)
            await create_alert(db, "default-silent-6h", "silent_period", "t1", "m", {})
            await create_alert(db, "default-tail-99", "tail_sweep", "t1", "m", {}, bracket="200-219",
                               shadow=True, side="yes", entry_price=99.5)
            for _ in range(2):  # 同一区间重复提醒只算一笔
                await create_alert(db, "default-settle-12h", "settlement_no", "t1", "m", {}, bracket="300-319",
                                   shadow=True, side="no", entry_price=99.0)
            await create_alert(db, "default-settle-12h", "settlement_no", "t1", "m", {}, bracket="220-239",
                               shadow=True, side="no", entry_price=98.0)
            visible = await list_alerts(db)
            shadow = await list_alerts(db, shadow=True)
            pending = await list_unsettled_trackings(db)
            n = await settle_tracking_alerts(db, "t1", 225)
            again = await settle_tracking_alerts(db, "t1", 225)
            return visible, shadow, pending, n, again, await get_track_record(db), await list_unsettled_trackings(db)
        finally:
            await db.close()

    visible, shadow, pending, n, again, record, pending_after = run(_go())
    assert [a["strategy_type"] for a in visible] == ["silent_period"]
    assert len(shadow) == 4 and all(a["shadow"] for a in shadow)
    assert pending == [{"tracking_id": "t1", "end_date": "2026-12-08T17:00:00.000Z"}]
    assert (n, again) == (4, 0) and pending_after == []
    by_id = {r["strategy_instance_id"]: r for r in record}
    # 最终 225 条：200-219 的 YES 输；300-319 的 NO 赢；220-239 的 NO 输
    assert by_id["default-tail-99"]["wins"] == 0 and by_id["default-tail-99"]["settled"] == 1
    settle = by_id["default-settle-12h"]
    assert (settle["signals"], settle["settled"], settle["wins"]) == (2, 2, 1)
    assert settle["periods"] == 1 and settle["loss_periods"] == 1
    assert settle["breakeven_win_rate"] == 0.985


def test_settle_outcome_and_wilson():
    from app.xmonitor.track_record import settle_outcome, wilson_lower_bound

    assert settle_outcome("200-219", "yes", 219) == "win"
    assert settle_outcome("200-219", "no", 219) == "loss"
    assert settle_outcome("240+", "no", 239) == "win"
    assert settle_outcome("<40", "yes", 39) == "win"
    assert settle_outcome("unknown", "yes", 10) is None
    assert settle_outcome("200-219", None, 10) is None
    # 28/28 全胜，下限也只有约 88%，远不到 99¢ 入场需要的 99%
    assert 0.87 < wilson_lower_bound(28, 28) < 0.89
    assert wilson_lower_bound(0, 0) is None


def test_poller_settles_only_after_grace(tmp_db, monkeypatch):
    from app.xmonitor import clients
    from app.xmonitor.database import list_alerts, upsert_tracking
    from app.xmonitor.poller import XMonitorPoller

    run(init_xmonitor_db())
    calls = []

    async def fake_tracking(tid, include_stats=True):
        calls.append(tid)
        return {"stats": {"total": 225}}

    monkeypatch.setattr(clients, "xtracker_get_tracking", fake_tracking)
    end = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)

    async def _go():
        db = await get_db()
        try:
            await upsert_tracking(db, "t1", "w", "2026-12-01T17:00:00.000Z", "2026-12-08T17:00:00.000Z", None, True)
            await create_alert(db, "default-tail-99", "tail_sweep", "t1", "m", {}, bracket="220-239",
                               shadow=True, side="yes", entry_price=99.5)
        finally:
            await db.close()
        p = XMonitorPoller()
        early = await p._settle_ended_trackings(now=end + timedelta(minutes=30))
        p._last_settle_check = None
        late = await p._settle_ended_trackings(now=end + timedelta(hours=2))
        throttled = await p._settle_ended_trackings(now=end + timedelta(hours=2, minutes=5))
        db = await get_db()
        try:
            return early, late, throttled, await list_alerts(db, shadow=True)
        finally:
            await db.close()

    early, late, throttled, alerts = run(_go())
    assert (early, late, throttled) == (0, 1, 0) and calls == ["t1"]
    assert alerts[0]["outcome"] == "win" and alerts[0]["final_count"] == 225


def test_strategy_type_check_dropped_without_losing_alerts(tmp_db):
    """老库带 CHECK 白名单：重建表后新类型能插入，引用它的历史提醒一条不少。"""
    con = sqlite3.connect(tmp_db)
    con.executescript("""
        CREATE TABLE xmonitor_strategy_instances (
            id TEXT PRIMARY KEY,
            strategy_type TEXT NOT NULL CHECK(strategy_type IN ('silent_period','tail_sweep','settlement_no','panic_fade')),
            name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, params TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE xmonitor_alerts (
            id TEXT PRIMARY KEY,
            strategy_instance_id TEXT NOT NULL REFERENCES xmonitor_strategy_instances(id) ON DELETE CASCADE,
            strategy_type TEXT NOT NULL, tracking_id TEXT NOT NULL, bracket TEXT,
            trigger_data TEXT NOT NULL DEFAULT '{}', message TEXT NOT NULL, polymarket_url TEXT NOT NULL DEFAULT '',
            feedback TEXT, feedback_note TEXT, created_at TEXT NOT NULL, feedback_at TEXT,
            push_sent INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO xmonitor_strategy_instances VALUES ('custom-1','tail_sweep','mine',1,'{"min_yes_price":98}','t','t');
        INSERT INTO xmonitor_alerts (id, strategy_instance_id, strategy_type, tracking_id, message, created_at)
        VALUES ('a1','custom-1','tail_sweep','t1','m','t'), ('a2','custom-1','tail_sweep','t1','m','t');
    """)
    con.commit()
    con.close()

    run(init_xmonitor_db())
    run(init_xmonitor_db())  # 幂等

    con = sqlite3.connect(tmp_db)
    try:
        assert con.execute("SELECT COUNT(*) FROM xmonitor_alerts").fetchone()[0] == 2
        types = dict(con.execute("SELECT id, strategy_type FROM xmonitor_strategy_instances"))
        assert types["custom-1"] == "tail_sweep" and types["default-early-no"] == "early_favorite_no"
        sql = con.execute("SELECT sql FROM sqlite_master WHERE name='xmonitor_strategy_instances'").fetchone()[0]
        assert "CHECK" not in sql
        con.execute("PRAGMA foreign_keys=ON")
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        con.close()


def test_recent_daily_post_rate(tmp_db):
    run(init_xmonitor_db())
    now = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)

    async def _go():
        db = await get_db()
        try:
            empty = await get_recent_daily_post_rate(db, now)
            # 窗口内 14 条，窗口外 1 条
            posts = [_post(f"p{i}", f"2026-12-0{2 + i % 6}T10:{i:02d}:00.000Z") for i in range(14)]
            posts.append(_post("old", "2026-11-30T10:00:00.000Z"))
            await save_historical_posts(db, posts)
            return empty, await get_recent_daily_post_rate(db, now)
        finally:
            await db.close()

    empty, rate = run(_go())
    assert empty == 0.0
    assert rate == 2.0
