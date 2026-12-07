"""Musk Quant background poller: 定时抓取市场并落价格快照。"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from app.database import get_db
from app.quant import clients, engine
from app.quant.database import (
    get_bj_daily_hourly,
    mark_alert_sent,
    prune_alert_log,
    save_alert,
    save_price_snapshot,
    was_alert_sent,
)
from app.xmonitor import push
from app.xmonitor.clients import xtracker_get_posts
from app.xmonitor.database import list_push_subscriptions

logger = logging.getLogger("quant.poller")

SNAPSHOT_INTERVAL = 300  # 5 分钟一次价格快照 + 预警评估
BOOKS_TIMEOUT = 60  # 订单簿拉取总时限，远小于快照间隔


class QuantPoller:
    def __init__(self):
        self._task: asyncio.Task | None = None
        self._running = False

        # gamma events 内存缓存（/api/quant/markets 用，快照循环顺带刷新）
        self.cached_events: list[dict[str, Any]] = []
        self.cached_at: float = 0.0
        self.last_snapshot_at: datetime | None = None

        # 滚动常量缓存（每小时重估一次）；日向量供 bootstrap 抽样复用
        self._constants: engine.Constants | None = None
        self._constants_at: float = 0.0
        self._day_vectors: list[list[int]] = []

    def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("Quant poller started")

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
        await clients.close_client()
        logger.info("Quant poller stopped")

    async def _loop(self):
        while self._running:
            try:
                await self.snapshot_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Quant snapshot error: %s", e)
            try:
                await self.evaluate_alerts_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Quant alert error: %s", e)
            await asyncio.sleep(SNAPSHOT_INTERVAL)

    async def snapshot_once(self):
        events = await clients.fetch_quant_events()
        if events:
            self.cached_events = events
            self.cached_at = time.time()

        now = datetime.now(timezone.utc)
        ts = now.isoformat()
        parsed = [(e.get("slug", ""), clients.parse_event_buckets(e)) for e in events]
        parsed = [(slug, buckets) for slug, buckets in parsed if slug and buckets]

        # 挂单量：拉取失败或超时只让对应列留空，不影响价格快照落库
        token_ids = [b["clob_token_id"] for _, buckets in parsed for b in buckets if b.get("clob_token_id")]
        books: dict[str, dict[str, Any]] = {}
        if token_ids:
            try:
                books = await asyncio.wait_for(clients.fetch_order_books(token_ids), timeout=BOOKS_TIMEOUT)
            except Exception as e:
                logger.warning("Order book fetch failed, sizes left empty: %r", e)
        for _, buckets in parsed:
            for b in buckets:
                b.update(clients.summarize_book(books.get(b.get("clob_token_id") or "")))

        db = await get_db()
        try:
            total = 0
            for slug, buckets in parsed:
                total += await save_price_snapshot(db, ts, slug, buckets)
            self.last_snapshot_at = now
            logger.info("Quant snapshot saved: %d events, %d bucket rows, %d/%d books",
                        len(events), total, len(books), len(token_ids))
        finally:
            await db.close()

    async def get_constants(self, max_age_seconds: float = 3600.0) -> engine.Constants:
        """滚动重估常量（近 90 天 BJ 日数据），样本不足时回退冻结默认值。"""
        if self._constants and time.time() - self._constants_at < max_age_seconds:
            return self._constants
        db = await get_db()
        try:
            rows = await get_bj_daily_hourly(db, days=90)
        finally:
            await db.close()
        today_bj = engine.bj_date_key(datetime.now(timezone.utc))
        self._constants = engine.constants_from_daily_rows(rows, today_bj)
        self._day_vectors = engine.day_vectors_from_rows(rows, today_bj)
        self._constants_at = time.time()
        logger.info(
            "Quant constants: source=%s days_used=%d baseline=%.1f",
            self._constants.source, self._constants.days_used, self._constants.daily_baseline,
        )
        return self._constants

    def remaining_samples(self, remaining_hours: float, now: datetime, n: int = 1000) -> list[int]:
        """剩余时段的 bootstrap 样本；数据不足（<21 完整天）返回空列表（调用方回退泊松）。"""
        if len(self._day_vectors) < engine.MIN_CALIBRATION_DAYS:
            return []
        bj = engine.bj_now(now)
        hours_to_midnight = 24 - bj.hour - bj.minute / 60
        n_full_days = max(0, round((remaining_hours - hours_to_midnight) / 24))
        return engine.bootstrap_remaining_samples(
            self._day_vectors, bj.hour, n_full_days, n_samples=n,
        )

    # ── 预警评估 ──────────────────────────────────────────

    def _current_event(self) -> dict[str, Any] | None:
        """已开始计数、最先到期的活跃市场（当前交易周期）。"""
        now = datetime.now(timezone.utc)
        candidates = []
        for e in self.cached_events:
            end_str = e.get("endDate")
            start_str = e.get("startTime") or e.get("startDate")
            if not end_str or not start_str:
                continue
            try:
                end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                start = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
            except ValueError:
                continue
            if start <= now < end:
                candidates.append((end, start, e))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0])
        return {"event": candidates[0][2], "start": candidates[0][1], "end": candidates[0][0]}

    async def evaluate_alerts_once(self):
        cur = self._current_event()
        if not cur:
            return
        event, start, end = cur["event"], cur["start"], cur["end"]
        slug = event.get("slug", "")
        now = datetime.now(timezone.utc)

        # 推文计数：xtracker 按窗口过滤（与结算口径一致）
        posts = await xtracker_get_posts("elonmusk", start.isoformat(), end.isoformat())
        current = len(posts)
        if current == 0:
            return  # 无数据时不评估，避免基于错误计数的假信号

        elapsed_days = max(1 / 24, (now - start).total_seconds() / 86400)
        pace = current / elapsed_days
        remaining_hours = max(0.0, (end - now).total_seconds() / 3600)

        # 今日（BJ）各小时计数：BJ 零点 = UTC 前一日 16:00
        bj_midnight_utc = engine.bj_now(now).replace(hour=0, minute=0, second=0, microsecond=0) - engine.BJ_OFFSET
        today_by_hour = [0] * 24
        for p in posts:
            created = p.get("createdAt")
            if not created:
                continue
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if dt >= bj_midnight_utc:
                today_by_hour[engine.bj_hour(dt)] += 1
        today_count = sum(today_by_hour)

        buckets = clients.parse_event_buckets(event)
        consts = await self.get_constants()
        samples = self.remaining_samples(remaining_hours, now)
        candidates = engine.build_alerts(
            buckets=buckets,
            current=current,
            today_count=today_count,
            pace=pace,
            remaining_hours=remaining_hours,
            event_slug=slug,
            now=now,
            today_by_hour=today_by_hour,
            consts=consts,
            samples=samples,
        )
        if not candidates:
            return

        db = await get_db()
        try:
            await prune_alert_log(db, engine.DEDUP_WINDOW_SECONDS * 2)
            subs = await list_push_subscriptions(db)
            for c in candidates:
                if await was_alert_sent(db, c.key, engine.DEDUP_WINDOW_SECONDS):
                    continue
                alert = await save_alert(db, c.key, c.level, c.title, c.detail, c.event_slug)
                await mark_alert_sent(db, c.key)
                logger.info("Quant alert [%s] %s", c.key, c.title)
                if subs:
                    await push.send_push_notification(
                        subs,
                        alert_id=alert["id"],
                        strategy_type="quant",
                        strategy_name=c.title,
                        message=c.detail,
                        polymarket_url=f"https://polymarket.com/event/{slug}" if slug else "",
                    )
        finally:
            await db.close()

    async def get_events(self, max_age_seconds: float = 60.0) -> list[dict[str, Any]]:
        """给 /api/quant/markets 用：缓存新鲜直接返回，否则现拉（失败回退旧缓存）。"""
        if self.cached_events and time.time() - self.cached_at < max_age_seconds:
            return self.cached_events
        try:
            events = await clients.fetch_quant_events()
            if events:
                self.cached_events = events
                self.cached_at = time.time()
            return events
        except Exception as e:
            logger.warning("gamma fetch failed, serving stale cache: %s", e)
            if self.cached_events:
                return self.cached_events
            raise


# Singleton instance
poller = QuantPoller()
