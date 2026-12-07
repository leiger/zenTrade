"""HTTP clients for the Musk Quant module (Polymarket gamma / xtracker / CLOB)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import httpx

logger = logging.getLogger("quant.clients")

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
XTRACKER_POSTS_URL = "https://xtracker.polymarket.com/api/users/elonmusk/posts"
CLOB_PRICES_URL = "https://clob.polymarket.com/prices-history"
CLOB_BOOKS_URL = "https://clob.polymarket.com/books"

# 订单簿批量接口实测（2026-12-06）：
# - GET /book?token_id=X 返回 {market, asset_id, timestamp, hash, bids, asks, min_order_size,
#   tick_size, neg_risk, last_trade_price}；bids/asks 元素为 {"price": "0.18", "size": "927.84"}（字符串）。
# - 排序：bids 价格升序、asks 价格降序，最优价都在列表末尾——不依赖顺序，按 max/min 取。
# - YES token 的 book：bids = YES 买方，asks = YES 卖方。
# - 批量 POST /books，body [{"token_id": X}, ...]，返回 list；单次上限 500 个（501 个返回
#   400 "Payload exceeds the limit"）。没有订单簿的 token 直接被省略（单查返回 404），
#   返回顺序不保证与请求一致，需按 asset_id 对回。3 个活跃市场 90 个 token 一次请求约 1.2–1.6s。
BOOKS_BATCH_SIZE = 100
BOOKS_CONCURRENCY = 3
DEPTH_WINDOW = 0.03  # 距最优价 3¢ 以内算深度

_http: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(timeout=15.0)
    return _http


async def close_client():
    global _http
    if _http and not _http.is_closed:
        await _http.aclose()
        _http = None


async def fetch_quant_events() -> list[dict[str, Any]]:
    """活跃的周度推文数市场（gamma 原始 JSON，与前端 /api/quant/markets 代理同形状）。"""
    r = await _client().get(
        GAMMA_EVENTS_URL,
        params={
            "series_slug": "elon-tweets",
            "closed": "false",
            "limit": "10",
            "order": "endDate",
            "ascending": "true",
        },
        headers={"Accept": "application/json"},
    )
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, list) else []


async def fetch_posts(limit: int = 100, offset: int = 0) -> Any:
    """xtracker 推文流水（与市场结算口径一致），原始 JSON 透传。"""
    r = await _client().get(
        XTRACKER_POSTS_URL,
        params={"limit": limit, "offset": offset},
        headers={"Accept": "application/json"},
    )
    r.raise_for_status()
    return r.json()


async def fetch_price_history(token_id: str, hours: int = 50) -> Any:
    """CLOB 单区间 YES token 小时级价格序列，原始 JSON 透传。"""
    start_ts = int(time.time() - hours * 3600)
    r = await _client().get(
        CLOB_PRICES_URL,
        params={"market": token_id, "interval": "1d", "fidelity": "60", "startTs": start_ts},
        headers={"Accept": "application/json"},
    )
    r.raise_for_status()
    return r.json()


async def fetch_order_books(token_ids: list[str]) -> dict[str, dict[str, Any]]:
    """批量拉 CLOB 订单簿 → {asset_id: book}。单批失败只记日志，不影响其它批。"""
    unique = list(dict.fromkeys(t for t in token_ids if t))
    chunks = [unique[i:i + BOOKS_BATCH_SIZE] for i in range(0, len(unique), BOOKS_BATCH_SIZE)]
    sem = asyncio.Semaphore(BOOKS_CONCURRENCY)
    books: dict[str, dict[str, Any]] = {}

    async def _one(chunk: list[str]) -> None:
        async with sem:
            try:
                r = await _client().post(
                    CLOB_BOOKS_URL,
                    json=[{"token_id": t} for t in chunk],
                    headers={"Accept": "application/json"},
                )
                r.raise_for_status()
                data = r.json()
            except Exception as e:
                logger.warning("CLOB books batch failed (%d tokens): %s", len(chunk), e)
                return
        for b in data if isinstance(data, list) else []:
            if isinstance(b, dict) and b.get("asset_id"):
                books[str(b["asset_id"])] = b

    await asyncio.gather(*(_one(c) for c in chunks))
    return books


def _levels(side: object) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for lv in side if isinstance(side, list) else []:
        try:
            out.append((float(lv["price"]), float(lv["size"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def summarize_book(book: dict[str, Any] | None, window: float = DEPTH_WINDOW) -> dict[str, float | None]:
    """订单簿 → 最优档数量 bid_size/ask_size + 距最优价 window 以内的累计数量 bid_depth/ask_depth。"""
    empty: dict[str, float | None] = {"bid_size": None, "ask_size": None, "bid_depth": None, "ask_depth": None}
    if not book:
        return empty
    bids, asks = _levels(book.get("bids")), _levels(book.get("asks"))
    out = dict(empty)
    eps = 1e-9  # 浮点边界：恰好 3¢ 的档也算进去
    if bids:
        best = max(p for p, _ in bids)
        out["bid_size"] = round(sum(s for p, s in bids if abs(p - best) < eps), 4)
        out["bid_depth"] = round(sum(s for p, s in bids if p >= best - window - eps), 4)
    if asks:
        best = min(p for p, _ in asks)
        out["ask_size"] = round(sum(s for p, s in asks if abs(p - best) < eps), 4)
        out["ask_depth"] = round(sum(s for p, s in asks if p <= best + window + eps), 4)
    return out


def parse_bucket_label(label: str) -> tuple[int, int | None]:
    """区间 label（"<90" / "90-109" / "≥250" / "250+"）→ (min, max)，max=None 表示开口。

    与前端 musk-quant-api.ts 的 parseBucketLabel 保持一致。
    """
    clean = re.sub(r"[\s,]", "", label)
    m = re.match(r"^[<＜](\d+)$", clean)
    if m:
        return 0, int(m.group(1)) - 1
    m = re.match(r"^[≥>＞](\d+)\+?$", clean) or re.match(r"^(\d+)\+$", clean)
    if m:
        return int(m.group(1)), None
    m = re.match(r"^(\d+)[-–—](\d+)$", clean)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 0, None


def parse_event_buckets(event: dict[str, Any]) -> list[dict[str, Any]]:
    """gamma event → 区间列表（label/bounds/bid/ask/last/volume），按下限升序。"""
    import json as _json

    buckets: list[dict[str, Any]] = []
    for m in event.get("markets", []) or []:
        label = m.get("groupItemTitle") or m.get("question") or "?"
        lower, upper = parse_bucket_label(label)
        bid = m.get("bestBid")
        ask = m.get("bestAsk")
        last = m.get("lastTradePrice")

        token_id = None
        try:
            ids = _json.loads(m.get("clobTokenIds") or "[]")
            token_id = ids[0] if ids else None
        except Exception:
            token_id = None

        buckets.append({
            "market_id": str(m.get("id", "")),
            "label": label,
            "lower_bound": lower,
            "upper_bound": upper,
            "best_bid": float(bid) if isinstance(bid, (int, float)) else None,
            "best_ask": float(ask) if isinstance(ask, (int, float)) else None,
            "last_trade": float(last) if isinstance(last, (int, float)) else None,
            "volume": float(m.get("volume1wk") or m.get("volume") or 0),
            "clob_token_id": token_id,
        })

    buckets.sort(key=lambda b: b["lower_bound"])
    return buckets
