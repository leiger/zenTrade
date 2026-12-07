"""Musk Quant database tables and queries.

价格快照 + 预警去重日志。推文流水复用 xmonitor_historical_posts（xmonitor 轮询器持续写入）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import aiosqlite

from app.database import get_db, fetchall

QUANT_SCHEMA = """
CREATE TABLE IF NOT EXISTS quant_price_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    event_slug  TEXT NOT NULL,
    market_id   TEXT NOT NULL,
    label       TEXT NOT NULL,
    lower_bound INTEGER NOT NULL DEFAULT 0,
    upper_bound INTEGER,
    best_bid    REAL,
    best_ask    REAL,
    last_trade  REAL,
    volume      REAL,
    bid_size    REAL,
    ask_size    REAL,
    bid_depth   REAL,
    ask_depth   REAL
);

CREATE INDEX IF NOT EXISTS idx_quant_snap_slug_ts ON quant_price_snapshots(event_slug, ts);

CREATE TABLE IF NOT EXISTS quant_alert_log (
    key     TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quant_alerts (
    id         TEXT PRIMARY KEY,
    key        TEXT NOT NULL,
    level      TEXT NOT NULL,
    title      TEXT NOT NULL,
    detail     TEXT NOT NULL,
    event_slug TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quant_morphology_log (
    id         TEXT PRIMARY KEY,
    event_slug TEXT NOT NULL,
    comparison TEXT NOT NULL,
    bj_date    TEXT NOT NULL,
    pattern    TEXT,
    confidence REAL NOT NULL DEFAULT 0,
    hours_left REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(event_slug, comparison, bj_date)
);
"""


# 与 scripts/backtest-strategies.py 的 SNAPSHOT_GAP_MINUTES 同一口径
SNAPSHOT_GAP_MINUTES = 15

# 挂单量列（F4），老库按需补列
SNAPSHOT_SIZE_COLUMNS = ("bid_size", "ask_size", "bid_depth", "ask_depth")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _migrate_snapshot_size_columns(db: aiosqlite.Connection) -> None:
    rows = await fetchall(db, "PRAGMA table_info(quant_price_snapshots)")
    if not rows:
        return
    col_names = {str(r["name"]) for r in rows}
    for col in SNAPSHOT_SIZE_COLUMNS:
        if col not in col_names:
            await db.execute(f"ALTER TABLE quant_price_snapshots ADD COLUMN {col} REAL")


async def init_quant_db():
    db = await get_db()
    try:
        await db.executescript(QUANT_SCHEMA)
        await _migrate_snapshot_size_columns(db)
        await db.commit()
    finally:
        await db.close()


# ── Price Snapshots ───────────────────────────────────────

async def save_price_snapshot(
    db: aiosqlite.Connection,
    ts: str,
    event_slug: str,
    buckets: list[dict],
) -> int:
    for b in buckets:
        await db.execute(
            """INSERT INTO quant_price_snapshots
            (ts, event_slug, market_id, label, lower_bound, upper_bound, best_bid, best_ask, last_trade, volume,
             bid_size, ask_size, bid_depth, ask_depth)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ts,
                event_slug,
                b.get("market_id", ""),
                b.get("label", ""),
                b.get("lower_bound", 0),
                b.get("upper_bound"),
                b.get("best_bid"),
                b.get("best_ask"),
                b.get("last_trade"),
                b.get("volume"),
                b.get("bid_size"),
                b.get("ask_size"),
                b.get("bid_depth"),
                b.get("ask_depth"),
            ),
        )
    await db.commit()
    return len(buckets)


async def get_price_snapshots(
    db: aiosqlite.Connection,
    event_slug: str,
    since: str | None = None,
    until: str | None = None,
    limit: int = 5000,
) -> list[dict]:
    where = ["event_slug = ?"]
    params: list = [event_slug]
    if since:
        where.append("ts >= ?")
        params.append(since)
    if until:
        where.append("ts < ?")
        params.append(until)
    sql = f"""
        SELECT ts, market_id, label, lower_bound, upper_bound, best_bid, best_ask, last_trade, volume,
               bid_size, ask_size, bid_depth, ask_depth
        FROM quant_price_snapshots
        WHERE {' AND '.join(where)}
        ORDER BY ts ASC
        LIMIT ?
    """
    params.append(limit)
    rows = await fetchall(db, sql, tuple(params))
    return [
        {
            "ts": r["ts"],
            "marketId": r["market_id"],
            "label": r["label"],
            "min": r["lower_bound"],
            "max": r["upper_bound"],
            "bestBid": r["best_bid"],
            "bestAsk": r["best_ask"],
            "lastTrade": r["last_trade"],
            "volume": r["volume"],
            "bidSize": r["bid_size"],
            "askSize": r["ask_size"],
            "bidDepth": r["bid_depth"],
            "askDepth": r["ask_depth"],
        }
        for r in rows
    ]


async def list_snapshot_slugs(db: aiosqlite.Connection) -> list[dict]:
    rows = await fetchall(
        db,
        """SELECT event_slug, COUNT(DISTINCT ts) AS snapshots, MIN(ts) AS first_ts, MAX(ts) AS last_ts
        FROM quant_price_snapshots GROUP BY event_slug ORDER BY last_ts DESC""",
    )
    return [
        {
            "slug": r["event_slug"],
            "snapshots": r["snapshots"],
            "firstTs": r["first_ts"],
            "lastTs": r["last_ts"],
        }
        for r in rows
    ]


def snapshot_continuity(
    ts_list: list[str], now: datetime, gap_minutes: int = SNAPSHOT_GAP_MINUTES,
) -> dict:
    """单个市场的快照时间戳 → 连续性统计（秒级去重，超过 gap_minutes 算一次断档）。"""
    secs = sorted({int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()) for t in ts_list})
    if not secs:
        return {"snapshots": 0, "firstTs": None, "lastTs": None, "gaps": 0,
                "maxGapSeconds": 0, "secondsSinceLast": None}
    deltas = [b - a for a, b in zip(secs, secs[1:])]
    first = datetime.fromtimestamp(secs[0], tz=timezone.utc).isoformat()
    last = datetime.fromtimestamp(secs[-1], tz=timezone.utc).isoformat()
    return {
        "snapshots": len(secs),
        "firstTs": first,
        "lastTs": last,
        "gaps": sum(1 for d in deltas if d > gap_minutes * 60),
        "maxGapSeconds": max(deltas) if deltas else 0,
        "secondsSinceLast": round(now.timestamp() - secs[-1]),
    }


async def get_snapshot_health(db: aiosqlite.Connection, now: datetime | None = None) -> list[dict]:
    """每个市场的快照连续性（/api/quant/snapshots/health）。"""
    now = now or datetime.now(timezone.utc)
    rows = await fetchall(
        db, "SELECT DISTINCT event_slug, ts FROM quant_price_snapshots ORDER BY event_slug, ts",
    )
    by_slug: dict[str, list[str]] = {}
    for r in rows:
        by_slug.setdefault(r["event_slug"], []).append(r["ts"])
    out = [{"slug": slug, **snapshot_continuity(tss, now)} for slug, tss in by_slug.items()]
    out.sort(key=lambda m: m["lastTs"] or "", reverse=True)
    return out


# ── Hourly Tweet Counts（源：xmonitor_historical_posts）───

async def get_hourly_counts(db: aiosqlite.Connection, days: int = 90) -> list[dict]:
    """近 N 天每 (UTC 日期, UTC 小时) 的推文计数。时区换算由调用方处理。"""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = await fetchall(
        db,
        """SELECT strftime('%Y-%m-%d', created_at) AS date,
                  CAST(strftime('%H', created_at) AS INTEGER) AS hour,
                  COUNT(*) AS count
        FROM xmonitor_historical_posts
        WHERE created_at >= ?
        GROUP BY date, hour
        ORDER BY date, hour""",
        (since,),
    )
    return [{"date": r["date"], "hour": r["hour"], "count": r["count"]} for r in rows]


# ── 滚动常量标定数据（BJ 日 × 小时计数）──────────────────

async def get_bj_daily_hourly(db: aiosqlite.Connection, days: int = 120) -> list[dict]:
    """近 N 天每 (北京时间日期, 小时) 的推文计数，滚动常量标定用。"""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = await fetchall(
        db,
        """SELECT strftime('%Y-%m-%d', datetime(created_at, '+8 hours')) AS bj_date,
                  CAST(strftime('%H', datetime(created_at, '+8 hours')) AS INTEGER) AS bj_hour,
                  COUNT(*) AS cnt
        FROM xmonitor_historical_posts
        WHERE created_at >= ?
        GROUP BY bj_date, bj_hour
        ORDER BY bj_date, bj_hour""",
        (since,),
    )
    return [{"date": r["bj_date"], "hour": r["bj_hour"], "count": r["cnt"]} for r in rows]


# ── Alert History ─────────────────────────────────────────

async def save_alert(
    db: aiosqlite.Connection,
    key: str,
    level: str,
    title: str,
    detail: str,
    event_slug: str,
) -> dict:
    import uuid

    aid = str(uuid.uuid4())
    now = _now_iso()
    await db.execute(
        "INSERT INTO quant_alerts (id, key, level, title, detail, event_slug, created_at) VALUES (?,?,?,?,?,?,?)",
        (aid, key, level, title, detail, event_slug, now),
    )
    await db.commit()
    return {"id": aid, "key": key, "level": level, "title": title,
            "detail": detail, "eventSlug": event_slug, "createdAt": now}


async def list_alerts(db: aiosqlite.Connection, limit: int = 50, offset: int = 0) -> list[dict]:
    rows = await fetchall(
        db,
        "SELECT * FROM quant_alerts ORDER BY created_at DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [
        {"id": r["id"], "key": r["key"], "level": r["level"], "title": r["title"],
         "detail": r["detail"], "eventSlug": r["event_slug"], "createdAt": r["created_at"]}
        for r in rows
    ]


# ── Morphology Verdict Log（每期每对比每 BJ 日一条，事后对照实际结果验证分类器）──

async def upsert_morphology_log(
    db: aiosqlite.Connection,
    event_slug: str,
    comparison: str,
    bj_date: str,
    pattern: str | None,
    confidence: float,
    hours_left: float,
) -> None:
    import uuid

    await db.execute(
        """INSERT INTO quant_morphology_log
        (id, event_slug, comparison, bj_date, pattern, confidence, hours_left, created_at)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(event_slug, comparison, bj_date) DO UPDATE SET
            pattern=excluded.pattern,
            confidence=excluded.confidence,
            hours_left=excluded.hours_left,
            created_at=excluded.created_at""",
        (str(uuid.uuid4()), event_slug, comparison, bj_date, pattern,
         confidence, hours_left, _now_iso()),
    )
    await db.commit()


async def list_morphology_log(db: aiosqlite.Connection, limit: int = 200) -> list[dict]:
    rows = await fetchall(
        db,
        "SELECT * FROM quant_morphology_log ORDER BY created_at DESC LIMIT ?",
        (limit,),
    )
    return [
        {"eventSlug": r["event_slug"], "comparison": r["comparison"], "bjDate": r["bj_date"],
         "pattern": r["pattern"], "confidence": r["confidence"], "hoursLeft": r["hours_left"],
         "createdAt": r["created_at"]}
        for r in rows
    ]


# ── Alert Dedup Log ───────────────────────────────────────

async def was_alert_sent(db: aiosqlite.Connection, key: str, window_seconds: int) -> bool:
    rows = await fetchall(db, "SELECT sent_at FROM quant_alert_log WHERE key = ?", (key,))
    if not rows:
        return False
    sent_at = datetime.fromisoformat(rows[0]["sent_at"])
    return (datetime.now(timezone.utc) - sent_at).total_seconds() < window_seconds


async def mark_alert_sent(db: aiosqlite.Connection, key: str) -> None:
    await db.execute(
        "INSERT INTO quant_alert_log (key, sent_at) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET sent_at = excluded.sent_at",
        (key, _now_iso()),
    )
    await db.commit()


async def prune_alert_log(db: aiosqlite.Connection, older_than_seconds: int) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=older_than_seconds)).isoformat()
    await db.execute("DELETE FROM quant_alert_log WHERE sent_at < ?", (cutoff,))
    await db.commit()
