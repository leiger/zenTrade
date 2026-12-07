from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from app.database import get_db
from app.quant import clients
from app.quant.database import (
    get_price_snapshots,
    get_snapshot_health,
    init_quant_db,
    save_price_snapshot,
    snapshot_continuity,
)
from conftest import run

OLD_SNAPSHOT_TABLE = """
CREATE TABLE quant_price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, event_slug TEXT NOT NULL,
    market_id TEXT NOT NULL, label TEXT NOT NULL, lower_bound INTEGER NOT NULL DEFAULT 0,
    upper_bound INTEGER, best_bid REAL, best_ask REAL, last_trade REAL, volume REAL
);
INSERT INTO quant_price_snapshots (ts, event_slug, market_id, label, best_bid, best_ask)
VALUES ('2026-12-01T00:00:00+00:00', 'slug-a', 'm1', '20-39', 0.1, 0.12);
"""


def _columns(path: str) -> list[str]:
    con = sqlite3.connect(path)
    try:
        return [r[1] for r in con.execute("PRAGMA table_info(quant_price_snapshots)")]
    finally:
        con.close()


def test_snapshot_migration_idempotent_on_old_db(tmp_db):
    con = sqlite3.connect(tmp_db)
    con.executescript(OLD_SNAPSHOT_TABLE)
    con.close()

    run(init_quant_db())
    run(init_quant_db())  # 第二次不应报错
    cols = _columns(tmp_db)
    for c in ("bid_size", "ask_size", "bid_depth", "ask_depth"):
        assert cols.count(c) == 1

    async def _read():
        db = await get_db()
        try:
            return await get_price_snapshots(db, "slug-a")
        finally:
            await db.close()

    (row,) = run(_read())
    assert row["bestBid"] == 0.1 and row["bidSize"] is None and row["askDepth"] is None


def test_save_and_read_sizes(tmp_db):
    run(init_quant_db())

    async def _go():
        db = await get_db()
        try:
            await save_price_snapshot(db, "2026-12-06T00:00:00+00:00", "slug-b", [
                {"market_id": "m1", "label": "20-39", "lower_bound": 20, "upper_bound": 39,
                 "best_bid": 0.18, "best_ask": 0.2, "bid_size": 927.84, "ask_size": 389.21,
                 "bid_depth": 2000.0, "ask_depth": 2500.0},
                {"market_id": "m2", "label": "40-59", "lower_bound": 40, "upper_bound": 59},
            ])
            return await get_price_snapshots(db, "slug-b")
        finally:
            await db.close()

    a, b = run(_go())
    assert (a["bidSize"], a["askSize"], a["bidDepth"], a["askDepth"]) == (927.84, 389.21, 2000.0, 2500.0)
    assert b["bidSize"] is None


# ── 订单簿 ───────────────────────────────────────────────

# 形状照 2026-12-06 实测：价格/数量为字符串，bids 升序、asks 降序（最优价在末尾）
REAL_SHAPED_BOOK = {
    "asset_id": "tok1",
    "bids": [{"price": "0.01", "size": "46126.01"}, {"price": "0.15", "size": "100"},
             {"price": "0.16", "size": "329.64"}, {"price": "0.17", "size": "957.61"},
             {"price": "0.18", "size": "927.84"}],
    "asks": [{"price": "0.99", "size": "9110"}, {"price": "0.24", "size": "50"},
             {"price": "0.23", "size": "10"}, {"price": "0.22", "size": "682.48"},
             {"price": "0.21", "size": "901.43"}, {"price": "0.2", "size": "389.21"}],
}


def test_summarize_book_best_level_and_depth():
    s = clients.summarize_book(REAL_SHAPED_BOOK)
    assert s["bid_size"] == 927.84
    assert s["ask_size"] == 389.21
    # 0.15 恰好在 3¢ 边界上，计入；0.01 不计
    assert s["bid_depth"] == round(927.84 + 957.61 + 329.64 + 100, 4)
    # ask 0.20~0.23 计入，0.24 和 0.99 不计
    assert s["ask_depth"] == round(389.21 + 901.43 + 682.48 + 10, 4)


def test_summarize_book_empty_and_one_sided():
    assert clients.summarize_book(None) == {"bid_size": None, "ask_size": None, "bid_depth": None, "ask_depth": None}
    s = clients.summarize_book({"bids": [], "asks": [{"price": "0.001", "size": "7973.87"}]})
    assert s["bid_size"] is None and s["ask_size"] == 7973.87


def test_fetch_order_books_batches_and_tolerates_failures(monkeypatch):
    monkeypatch.setattr(clients, "BOOKS_BATCH_SIZE", 2)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        ids = [x["token_id"] for x in body]
        calls.append(ids)
        if "bad" in ids:
            return httpx.Response(500, json={"error": "boom"})
        # 模拟：没有订单簿的 token 被省略，且顺序打乱
        return httpx.Response(200, json=[{"asset_id": t, "bids": [], "asks": []} for t in reversed(ids) if t != "nobook"])

    async def _go():
        clients._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await clients.fetch_order_books(["a", "b", "nobook", "bad", "a", ""])
        finally:
            await clients.close_client()

    books = run(_go())
    assert sorted(books) == ["a", "b"]
    assert sorted(len(c) for c in calls) == [2, 2]  # 去重去空后 4 个 token，分 2 批


# ── 连续性 ───────────────────────────────────────────────

def test_snapshot_continuity_gaps():
    base = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    offsets_min = [0, 5, 10, 10, 30, 35, 60]  # 10→30（20 分钟）、35→60（25 分钟）两次断档
    ts = [(base + timedelta(minutes=m)).isoformat() for m in offsets_min]
    out = snapshot_continuity(ts, now=base + timedelta(minutes=62))
    assert out["snapshots"] == 6
    assert out["gaps"] == 2
    assert out["maxGapSeconds"] == 25 * 60
    assert out["secondsSinceLast"] == 120
    assert out["firstTs"].startswith("2026-12-06T00:00:00")


def test_snapshot_continuity_exactly_15_min_is_not_a_gap():
    base = datetime(2026, 12, 6, tzinfo=timezone.utc)
    ts = [base.isoformat(), (base + timedelta(minutes=15)).isoformat()]
    assert snapshot_continuity(ts, now=base + timedelta(minutes=15))["gaps"] == 0
    assert snapshot_continuity([], now=base)["snapshots"] == 0


def test_get_snapshot_health_groups_by_slug(tmp_db):
    run(init_quant_db())

    async def _go():
        db = await get_db()
        try:
            for ts in ("2026-12-06T00:00:00+00:00", "2026-12-06T00:05:00+00:00"):
                await save_price_snapshot(db, ts, "slug-a", [{"market_id": "1", "label": "x"}, {"market_id": "2", "label": "y"}])
            await save_price_snapshot(db, "2026-12-06T01:00:00+00:00", "slug-b", [{"market_id": "1", "label": "x"}])
            return await get_snapshot_health(db, now=datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc))
        finally:
            await db.close()

    out = {m["slug"]: m for m in run(_go())}
    assert out["slug-a"]["snapshots"] == 2 and out["slug-a"]["gaps"] == 0
    assert out["slug-a"]["secondsSinceLast"] == 55 * 60
    assert out["slug-b"]["snapshots"] == 1
