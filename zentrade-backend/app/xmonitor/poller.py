"""Background poller: periodically fetches data from XTracker/Polymarket and runs strategy evaluation."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.database import get_db
from app.xmonitor import clients, push
from app.xmonitor.database import (
    create_alert,
    get_alert_throttle_rows,
    get_latest_historical_post_at,
    get_recent_daily_post_rate,
    list_push_subscriptions,
    list_strategies,
    list_unsettled_trackings,
    reconcile_posts_window,
    settle_tracking_alerts,
    upsert_tracking,
    save_historical_posts,
)
from app.xmonitor.models import ApiHealthStatus
from app.xmonitor.strategy import StrategyEngine

logger = logging.getLogger("xmonitor.poller")

POLL_INTERVAL = 150  # 2.5 minutes
MARKET_POLL_INTERVAL = 300  # 5 minutes
# 行情缓存超过该秒数视为过期：本轮不给依赖价格的策略传区间
MARKET_STALE_SECONDS = 600
# 周期结束后等这么久再取最终条数记输赢（给 xtracker 的计数留收尾时间）
SETTLE_GRACE_SECONDS = 3600
SETTLE_CHECK_INTERVAL = 1800


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_market_stale(market: dict | None, now: datetime, max_age_seconds: float = MARKET_STALE_SECONDS) -> bool:
    """无行情、无 fetched_at 或超过 max_age_seconds 都算过期。"""
    if not market:
        return True
    fetched_at = _parse_iso(market.get("fetched_at"))
    if fetched_at is None:
        return True
    return (now - fetched_at).total_seconds() > max_age_seconds


def brackets_for_strategies(market: dict | None, now: datetime, max_age_seconds: float = MARKET_STALE_SECONDS) -> list[dict]:
    """行情新鲜才返回区间；过期返回空列表，tail_sweep/settlement_no/panic_fade 因此跳过，silent_period 不受影响。"""
    if is_market_stale(market, now, max_age_seconds):
        return []
    return market.get("brackets", []) if market else []


def summarize_market_fetch(attempted: int, failed: int, last_error: str | None = None) -> tuple[str, str | None]:
    """(status, error)：全部失败记 error；部分失败仍 ok 但写明失败数；全成功无错误。"""
    if attempted == 0 or failed == 0:
        return "ok", None
    if failed >= attempted:
        return "error", f"all {attempted} markets failed" + (f": {last_error}" if last_error else "")
    return "ok", f"{failed}/{attempted} markets failed" + (f": {last_error}" if last_error else "")


def global_last_post_at(per_tracking: dict[str, datetime | None], fallback: datetime | None = None) -> datetime | None:
    """账号全局最后一条推：各周期最后一条里最新的；都为空用 fallback（库里最新 created_at）。"""
    candidates = [dt for dt in per_tracking.values() if dt is not None]
    if candidates:
        return max(candidates)
    return fallback


COUNT_LAG_MIN_GAP = 20  # 市场下限比我们的计数高出这么多条以上才算矛盾


def count_contradicted_by_market(post_count: int, brackets: list[dict], expected_remaining: float) -> bool:
    """市场已经把计数附近的区间全部定价为零时，说明 xtracker 的计数落后于真实发推数。

    xtracker 会在不报错的情况下停更数小时（2026-12-06 19:30 → 12-07 07:20 UTC，
    一次补回 55 条），期间沉默时长和 gap 都是假的。判据：YES ≥1¢ 的最低区间下限，
    比当前计数高出 max(20, 2 × 按节奏预计的剩余条数) 以上。
    """
    priced = [b["lower_bound"] for b in brackets if b.get("yes_price", 0) >= 1]
    if not priced:
        return False
    return min(priced) - post_count > max(COUNT_LAG_MIN_GAP, 2 * expected_remaining)


def pace_per_day(post_count: int, start_dt: datetime | None, now: datetime) -> float:
    """本周期到现在的日均条数（至少按 1 小时算），与回测脚本、quant poller 同一口径。

    不能用 xtracker 的 stats.pace：它是「按当前速度推到周期结束的总条数」，不是每天多少条。
    线上曾把它当日均用，settlement_no 的门槛因此被放大了约一个周期长度的倍数，周度市场几乎从不触发。
    """
    if start_dt is None or start_dt > now:
        return 0.0
    elapsed_days = max(1 / 24, (now - start_dt).total_seconds() / 86400)
    return post_count / elapsed_days


def expected_remaining_posts(
    post_count: int, start_dt: datetime | None, end_dt: datetime, now: datetime, baseline_per_day: float = 0.0,
) -> float:
    """按节奏预计本周期还会发多少条，节奏取「本周期日均」与「账号近 7 天日均」中较大的。

    只用本周期日均时，周期刚开始（计数 0、节奏 0）预计剩余条数是 0，守卫的门槛塌到 20 条，
    而周度市场开盘时低区间本来就不到 1¢，于是在第一条推之前每轮都误报（2026-12-08 17:00–17:33 UTC）。
    """
    pace = max(pace_per_day(post_count, start_dt, now), baseline_per_day)
    return pace * max(0.0, (end_dt - now).total_seconds()) / 86400


def check_count_mismatch(api_posts: int, stats_total: object) -> dict[str, int] | None:
    """接口返回条数与 stats.total 不一致时返回两个数；stats 缺失无法比较时返回 None。

    实测两者口径相同且推文接口无上限（见 clients.xtracker_get_posts），因此严格比较；
    两次请求之间恰好来了新推会造成一轮的瞬时不一致，下一轮自愈。
    """
    if not isinstance(stats_total, (int, float)):
        return None
    if int(stats_total) == api_posts:
        return None
    return {"api_posts": api_posts, "stats_total": int(stats_total)}


class XMonitorPoller:
    """Singleton background poller that drives the monitoring loop."""

    def __init__(self):
        self.engine = StrategyEngine()
        self.api_health = ApiHealthStatus()
        self._ws_connections: list[Any] = []
        self._task: asyncio.Task | None = None
        self._market_task: asyncio.Task | None = None
        self._running = False

        # Cached state — per-tracking
        self.active_trackings: list[dict] = []
        self.tracking_posts: dict[str, list[dict]] = {}  # tracking_id -> posts
        self.tracking_post_count: dict[str, int] = {}
        self.tracking_last_post_at: dict[str, datetime | None] = {}
        self.tracking_count_mismatch: dict[str, dict[str, int]] = {}
        self.market_data: dict[str, dict] = {}  # tracking_id -> market event
        self.last_polled_at: datetime | None = None
        self._refreshing = False
        self._throttles_seeded = False
        self._last_settle_check: datetime | None = None

    def register_ws(self, ws):
        self._ws_connections.append(ws)

    def unregister_ws(self, ws):
        self._ws_connections = [w for w in self._ws_connections if w is not ws]

    async def _broadcast_ws(self, msg_type: str, data: dict):
        import json
        payload = json.dumps({"type": msg_type, "data": data})
        dead = []
        for ws in self._ws_connections:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.unregister_ws(ws)

    def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        self._market_task = asyncio.create_task(self._market_poll_loop())
        logger.info("XMonitor poller started")

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
        if self._market_task:
            self._market_task.cancel()
        await clients.close_client()
        logger.info("XMonitor poller stopped")

    def _get_soonest_tracking(self) -> dict | None:
        """Return the tracking whose endDate is closest to now (but still in the future or just ended)."""
        now = datetime.now(timezone.utc)
        best = None
        best_delta = None
        for t in self.active_trackings:
            end_str = t.get("endDate", "")
            if not end_str:
                continue
            try:
                end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
            except ValueError:
                continue
            delta = abs((end_dt - now).total_seconds())
            if best_delta is None or delta < best_delta:
                best_delta = delta
                best = t
        return best

    async def manual_refresh(self):
        """Trigger an immediate poll cycle (called from API endpoint)."""
        if self._refreshing:
            return
        self._refreshing = True
        try:
            await self._poll_xtracker()
            await self._poll_polymarket()
            await self._run_strategies()
        finally:
            self._refreshing = False

    # ── Main Poll Loop ────────────────────────────────────

    async def _poll_loop(self):
        while self._running:
            try:
                await self._poll_xtracker()
                await self._run_strategies()
                await self._settle_ended_trackings()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Poll loop error: %s", e)
            await asyncio.sleep(POLL_INTERVAL)

    async def _market_poll_loop(self):
        while self._running:
            try:
                await self._poll_polymarket()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Market poll error: %s", e)
            await asyncio.sleep(MARKET_POLL_INTERVAL)

    # ── XTracker Polling ──────────────────────────────────

    async def _poll_xtracker(self):
        prev_status = self.api_health.xtracker
        try:
            self.active_trackings = await clients.xtracker_get_active_trackings("elonmusk")
            self.api_health.xtracker = "ok"
            self.api_health.xtracker_error = None
            self.api_health.xtracker_last_success = datetime.now(timezone.utc).isoformat()

            # Fetch posts and stats for EACH tracking
            db = await get_db()
            try:
                for t in self.active_trackings:
                    tid = t.get("id", "")
                    start_date = t.get("startDate", "")
                    end_date = t.get("endDate", "")

                    await upsert_tracking(
                        db,
                        tracking_id=tid,
                        title=t.get("title", ""),
                        start_date=start_date,
                        end_date=end_date,
                        market_link=t.get("marketLink"),
                        is_active=t.get("isActive", True)
                    )

                    posts: list[dict] | None = None
                    try:
                        posts = await clients.xtracker_get_posts("elonmusk", start_date, end_date)
                        self.tracking_posts[tid] = posts
                        self.tracking_post_count[tid] = len(posts)

                        if posts:
                            await save_historical_posts(db, posts)
                            
                            latest = max(posts, key=lambda p: p.get("createdAt", ""))
                            self.tracking_last_post_at[tid] = datetime.fromisoformat(
                                latest["createdAt"].replace("Z", "+00:00")
                            )
                        else:
                            self.tracking_last_post_at[tid] = None
                    except Exception as e:
                        logger.warning("Failed to fetch posts for tracking %s: %s", tid, e)

                    stats_total = None
                    try:
                        stats = await clients.xtracker_get_tracking(tid)
                        t["_stats"] = stats.get("stats", {})
                        stats_total = t["_stats"].get("total")
                    except Exception:
                        pass

                    if posts is not None:
                        await self._reconcile_posts(db, tid, start_date, end_date, posts, stats_total)
            finally:
                await db.close()

            self.last_polled_at = datetime.now(timezone.utc)

            if prev_status == "error" and self.api_health.xtracker == "ok":
                await self._notify_api_recovery("xtracker")

            await self._broadcast_ws("status_update", self._build_status_data())

        except Exception as e:
            self.api_health.xtracker = "error"
            self.api_health.xtracker_error = str(e)
            if prev_status == "ok":
                await self._notify_api_down("xtracker", str(e))
            await self._broadcast_ws("api_health_change", {
                "api": "xtracker",
                "status": "error",
                "error": str(e),
            })

    async def _reconcile_posts(
        self, db, tid: str, start_date: str, end_date: str, posts: list[dict], stats_total: object,
    ) -> None:
        """计数对账 + 缺失标记。仅在本轮返回非空且与 stats.total 一致时才标记缺失，防误标。"""
        mismatch = check_count_mismatch(len(posts), stats_total)
        if mismatch:
            logger.warning(
                "Post count mismatch for tracking %s: api_posts=%d stats_total=%d",
                tid, mismatch["api_posts"], mismatch["stats_total"],
            )
            self.tracking_count_mismatch[tid] = mismatch
        else:
            self.tracking_count_mismatch.pop(tid, None)

        can_mark = bool(posts) and stats_total is not None and mismatch is None
        try:
            marked = await reconcile_posts_window(
                db, start_date, end_date,
                [str(p["id"]) for p in posts if p.get("id")],
                mark_missing=can_mark,
            )
            if marked:
                logger.warning("Marked %d posts missing in tracking %s window", marked, tid)
        except Exception as e:
            logger.warning("Post reconcile failed for tracking %s: %s", tid, e)

    # ── Polymarket Polling ────────────────────────────────

    async def _poll_polymarket(self):
        prev_status = self.api_health.polymarket
        try:
            attempted = 0
            failed = 0
            last_error: str | None = None
            for t in self.active_trackings:
                tid = t.get("id", "")
                market_link = t.get("marketLink", "")
                if not market_link:
                    continue
                attempted += 1
                try:
                    market = await clients.fetch_market_for_tracking(t)
                    if market:
                        self.market_data[tid] = market
                    else:
                        failed += 1
                        last_error = f"no market for tracking {tid}"
                except Exception as e:
                    failed += 1
                    last_error = str(e)
                    logger.warning("Failed to fetch market for tracking %s: %s", tid, e)

            status, error = summarize_market_fetch(attempted, failed, last_error)
            if status == "error":
                raise RuntimeError(error)

            self.api_health.polymarket = "ok"
            self.api_health.polymarket_error = error
            self.api_health.polymarket_last_success = datetime.now(timezone.utc).isoformat()

            if prev_status == "error":
                await self._notify_api_recovery("polymarket")

            await self._broadcast_ws("market_update", {"markets": {k: v for k, v in self.market_data.items()}})

        except Exception as e:
            self.api_health.polymarket = "error"
            self.api_health.polymarket_error = str(e)
            if prev_status == "ok":
                await self._notify_api_down("polymarket", str(e))

    # ── Strategy Evaluation ───────────────────────────────

    async def _seed_throttles(self, db) -> None:
        """首次评估前从 xmonitor_alerts 灌回节流表，避免重启后重发。"""
        rows = await get_alert_throttle_rows(db)
        n = self.engine.seed_throttles(rows)
        self._throttles_seeded = True
        logger.info("Seeded %d throttle keys from alert history", n)

    async def _settle_ended_trackings(self, now: datetime | None = None) -> int:
        """周期结束满 1 小时后，取 xtracker 的最终条数给该周期的信号记输赢。

        最终条数用 stats.total（市场结算用的同一个计数）；取不到就留到下一轮，不用本地条数顶替。"""
        now = now or datetime.now(timezone.utc)
        if self._last_settle_check and (now - self._last_settle_check).total_seconds() < SETTLE_CHECK_INTERVAL:
            return 0
        self._last_settle_check = now
        settled = 0
        db = await get_db()
        try:
            for row in await list_unsettled_trackings(db):
                end_dt = _parse_iso(row["end_date"])
                if end_dt is None or (now - end_dt).total_seconds() < SETTLE_GRACE_SECONDS:
                    continue
                try:
                    tracking = await clients.xtracker_get_tracking(row["tracking_id"])
                    total = (tracking.get("stats") or {}).get("total")
                except Exception as e:
                    logger.warning("Settle: failed to fetch tracking %s: %s", row["tracking_id"], e)
                    continue
                if not isinstance(total, int):
                    continue
                n = await settle_tracking_alerts(db, row["tracking_id"], total)
                settled += n
                logger.info("Settled %d signals for tracking %s (final count %d)", n, row["tracking_id"], total)
        finally:
            await db.close()
        return settled

    async def _run_strategies(self):
        if not self.active_trackings:
            return

        db = await get_db()
        try:
            if not self._throttles_seeded:
                try:
                    await self._seed_throttles(db)
                except Exception as e:
                    # 灌回失败宁可本轮不评估，也不重发
                    logger.exception("Throttle seeding failed, skipping evaluation: %s", e)
                    return

            strategies = await list_strategies(db)
            subs = await list_push_subscriptions(db)

            now = datetime.now(timezone.utc)
            fallback = None
            if all(v is None for v in self.tracking_last_post_at.values()):
                fallback = await get_latest_historical_post_at(db)
            account_last_post_at = global_last_post_at(self.tracking_last_post_at, fallback)

            # 任一周期的计数被市场否定，说明 xtracker 整体落后，本轮全部不评估
            baseline = await get_recent_daily_post_rate(db, now)
            for tracking in self.active_trackings:
                tid = tracking.get("id", "")
                start_dt = _parse_iso(tracking.get("startDate"))
                end_dt = _parse_iso(tracking.get("endDate"))
                if start_dt is None or start_dt > now or end_dt is None or end_dt <= now:
                    continue
                count = self.tracking_post_count.get(tid, 0)
                expected = expected_remaining_posts(count, start_dt, end_dt, now, baseline)
                if count_contradicted_by_market(count, brackets_for_strategies(self.market_data.get(tid), now), expected):
                    logger.warning("xtracker count %d for tracking %s is behind the market, skipping strategies", count, tid)
                    return

            for tracking in self.active_trackings:
                tid = tracking.get("id", "")
                end_date_str = tracking.get("endDate", "")
                if end_date_str:
                    end_dt = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
                    remaining = max(0, (end_dt - datetime.now(timezone.utc)).total_seconds())
                else:
                    remaining = 0

                post_count = self.tracking_post_count.get(tid, 0)
                # 沉默按账号全局算；尚未开始计数的周期不评估沉默
                start_dt = _parse_iso(tracking.get("startDate"))
                started = start_dt is None or start_dt <= now
                last_post_at = account_last_post_at if started else None

                market = self.market_data.get(tid)
                market_url = market.get("polymarket_url", "") if market else ""
                # 周期还没开始：计数恒为 0、节奏为 0，依赖价格的策略一律不评估
                brackets = brackets_for_strategies(market, now) if started else []
                if started and market and not brackets and is_market_stale(market, now):
                    logger.warning("Market data stale for tracking %s (fetched_at=%s), skipping price strategies",
                                   tid, market.get("fetched_at"))

                candidates = self.engine.evaluate(
                    strategies=strategies,
                    tracking_id=tid,
                    post_count=post_count,
                    last_post_at=last_post_at,
                    remaining_seconds=remaining,
                    brackets=brackets,
                    market_url=market_url,
                    pace=pace_per_day(post_count, start_dt, now),
                    now=now,
                    period_seconds=(end_dt - start_dt).total_seconds() if end_date_str and start_dt else None,
                )

                for c in candidates:
                    strat = next((s for s in strategies if s["id"] == c.strategy_instance_id), {})
                    # 影子策略：照常落库记战绩，不推送、不进提醒流
                    is_shadow = strat.get("stage") == "shadow"
                    alert = await create_alert(
                        db,
                        strategy_instance_id=c.strategy_instance_id,
                        strategy_type=c.strategy_type,
                        tracking_id=c.tracking_id,
                        message=c.message,
                        trigger_data=c.trigger_data,
                        bracket=c.bracket,
                        polymarket_url=c.polymarket_url,
                        push_sent=bool(subs) and not is_shadow,
                        shadow=is_shadow,
                        side=c.side,
                        entry_price=c.entry_price,
                    )
                    if is_shadow:
                        continue

                    if subs:
                        await push.send_push_notification(
                            subs,
                            alert_id=alert["id"],
                            strategy_type=c.strategy_type,
                            strategy_name=strat.get("name", c.strategy_type),
                            message=c.message,
                            polymarket_url=c.polymarket_url,
                        )

                    await self._broadcast_ws("new_alert", alert)
        finally:
            await db.close()

    # ── API Health Notifications ──────────────────────────

    async def _notify_api_down(self, api_name: str, error: str):
        db = await get_db()
        try:
            subs = await list_push_subscriptions(db)
            if subs:
                msg = f"[API DOWN] {api_name} unavailable — bots may be offline, price mispricing possible"
                await push.send_api_health_push(subs, api_name, "error", msg)
        finally:
            await db.close()

    async def _notify_api_recovery(self, api_name: str):
        db = await get_db()
        try:
            subs = await list_push_subscriptions(db)
            if subs:
                msg = f"[API RECOVERED] {api_name} is back online"
                await push.send_api_health_push(subs, api_name, "ok", msg)
        finally:
            await db.close()

    # ── Data Builders ─────────────────────────────────────

    def _build_status_data(self) -> dict:
        now = datetime.now(timezone.utc)

        # Sort trackings: soonest endDate first
        sorted_trackings = sorted(
            self.active_trackings,
            key=lambda t: abs(
                (datetime.fromisoformat(t.get("endDate", "2099-01-01T00:00:00+00:00").replace("Z", "+00:00")) - now).total_seconds()
            ),
        )

        # Use soonest tracking for the headline stats
        soonest = sorted_trackings[0] if sorted_trackings else None
        soonest_tid = soonest.get("id", "") if soonest else ""
        post_count = self.tracking_post_count.get(soonest_tid, 0)
        last_post_at = self.tracking_last_post_at.get(soonest_tid)

        secs_since_last = None
        if last_post_at:
            secs_since_last = (now - last_post_at).total_seconds()

        trackings_out = []
        for t in sorted_trackings:
            tid = t.get("id", "")
            stats = t.get("_stats", {})
            trackings_out.append({
                "id": tid,
                "title": t.get("title", ""),
                "start_date": t.get("startDate", ""),
                "end_date": t.get("endDate", ""),
                "market_link": t.get("marketLink"),
                "is_active": t.get("isActive", True),
                "total_posts": self.tracking_post_count.get(tid, stats.get("total", 0)),
                "stats_total": stats.get("total"),
                # 接口返回条数与 stats.total 不一致时给出两个数，一致为 None
                "count_mismatch": self.tracking_count_mismatch.get(tid),
                "pace": stats.get("pace", 0),
                # xtracker 不返回日均，自己按已过去的时间算
                "daily_average": round(pace_per_day(
                    self.tracking_post_count.get(tid, stats.get("total", 0)),
                    _parse_iso(t.get("startDate")),
                    datetime.now(timezone.utc),
                ), 1),
            })

        return {
            "user_handle": "elonmusk",
            "api_health": self.api_health.model_dump(),
            "active_trackings": trackings_out,
            "current_post_count": post_count,
            "last_post_at": last_post_at.isoformat() if last_post_at else None,
            "seconds_since_last_post": secs_since_last,
            "last_polled_at": self.last_polled_at.isoformat() if self.last_polled_at else None,
        }


# Singleton instance
poller = XMonitorPoller()
