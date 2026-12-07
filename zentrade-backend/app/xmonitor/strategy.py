"""Strategy engine: evaluates conditions and generates throttled alerts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("xmonitor.strategy")

# 键里不含区间的策略：同一 (策略实例, 周期) 只有一个节流键
UNBRACKETED_STRATEGY_TYPES = ("silent_period", "panic_fade")


@dataclass
class ThrottleKey:
    strategy_instance_id: str
    tracking_id: str
    bracket: str | None = None

    def __hash__(self):
        return hash((self.strategy_instance_id, self.tracking_id, self.bracket))

    def __eq__(self, other):
        if not isinstance(other, ThrottleKey):
            return False
        return (self.strategy_instance_id, self.tracking_id, self.bracket) == (other.strategy_instance_id, other.tracking_id, other.bracket)


@dataclass
class ThrottleState:
    last_alert_at: datetime | None = None
    alert_count: int = 0


@dataclass
class AlertCandidate:
    strategy_instance_id: str
    strategy_type: str
    tracking_id: str
    bracket: str | None
    message: str
    trigger_data: dict[str, Any]
    polymarket_url: str = ""
    # 这条信号对应的方向与当时的可成交买价（¢），结算后据此记输赢；纯信息类提醒为 None
    side: str | None = None
    entry_price: float | None = None


def build_brackets_snapshot(brackets: list[dict[str, Any]], post_count: int) -> list[dict[str, Any]]:
    """当前计数所在区间 + 上方相邻两个区间的盘口（bracket / yes_bid / yes_ask）。"""
    ordered = sorted(brackets, key=lambda b: b.get("lower_bound", 0))
    for i, b in enumerate(ordered):
        upper = b.get("upper_bound")
        if b.get("lower_bound", 0) <= post_count and (upper is None or post_count <= upper):
            return [
                {"bracket": x.get("bracket_range"), "yes_bid": x.get("yes_bid"), "yes_ask": x.get("yes_ask")}
                for x in ordered[i:i + 3]
            ]
    return []


class StrategyEngine:
    """Evaluate strategy conditions against current monitoring data."""

    def __init__(self):
        self._throttles: dict[ThrottleKey, ThrottleState] = {}

    def reset_throttle(self, strategy_instance_id: str, tracking_id: str, bracket: str | None = None):
        key = ThrottleKey(strategy_instance_id, tracking_id, bracket)
        self._throttles.pop(key, None)

    def reset_all_for_strategy(self, strategy_instance_id: str):
        keys_to_remove = [k for k in self._throttles if k.strategy_instance_id == strategy_instance_id]
        for k in keys_to_remove:
            del self._throttles[k]

    def seed_throttles(self, rows: list[dict[str, Any]]) -> int:
        """从历史提醒灌回节流表（重启后不重发）。

        rows: {strategy_instance_id, strategy_type, tracking_id, bracket, last_alert_at, alert_count}，
        silent_period / panic_fade 的键不含区间，按 (实例, 周期) 归并：取最近时间、条数相加。
        alert_count ≥ 1 即保住 interval=None「每键只发一次」的语义。
        """
        seeded: dict[ThrottleKey, ThrottleState] = {}
        for r in rows:
            bracket = None if r.get("strategy_type") in UNBRACKETED_STRATEGY_TYPES else r.get("bracket")
            key = ThrottleKey(r["strategy_instance_id"], r["tracking_id"], bracket)
            last_at = r.get("last_alert_at")
            if isinstance(last_at, str):
                last_at = datetime.fromisoformat(last_at.replace("Z", "+00:00"))
            if last_at is not None and last_at.tzinfo is None:
                last_at = last_at.replace(tzinfo=timezone.utc)
            state = seeded.setdefault(key, ThrottleState())
            if last_at is not None and (state.last_alert_at is None or last_at > state.last_alert_at):
                state.last_alert_at = last_at
            state.alert_count += int(r.get("alert_count") or 0)
        for key, state in seeded.items():
            # 内存里已有更新的状态时不覆盖
            current = self._throttles.get(key)
            if current and current.last_alert_at and state.last_alert_at and current.last_alert_at >= state.last_alert_at:
                continue
            self._throttles[key] = state
        return len(seeded)

    def _should_fire(self, key: ThrottleKey, interval_minutes: float | None, now: datetime | None = None) -> bool:
        """Check if enough time has elapsed since last alert for this key."""
        state = self._throttles.get(key)
        if state is None:
            return True
        if state.last_alert_at is None:
            return True
        if interval_minutes is None:
            return state.alert_count == 0
        elapsed = ((now or datetime.now(timezone.utc)) - state.last_alert_at).total_seconds()
        return elapsed >= interval_minutes * 60

    def _record_fire(self, key: ThrottleKey, now: datetime | None = None):
        state = self._throttles.setdefault(key, ThrottleState())
        state.last_alert_at = now or datetime.now(timezone.utc)
        state.alert_count += 1

    def evaluate(
        self,
        strategies: list[dict[str, Any]],
        tracking_id: str,
        post_count: int,
        last_post_at: datetime | None,
        remaining_seconds: float,
        brackets: list[dict[str, Any]],
        market_url: str = "",
        pace: float = 0.0,
        now: datetime | None = None,
        period_seconds: float | None = None,
    ) -> list[AlertCandidate]:
        """Run all enabled strategies and return alerts that should fire.

        last_post_at 由调用方传账号全局最后一条推（不是本周期内的）；
        brackets 为空表示行情缺失或过期，依赖价格的策略自然不触发。
        """
        now = now or datetime.now(timezone.utc)
        alerts: list[AlertCandidate] = []

        for strat in strategies:
            if not strat.get("enabled") or strat.get("stage") == "retired":
                continue
            stype = strat["strategy_type"]
            params = strat.get("params", {})
            sid = strat["id"]

            if stype == "silent_period":
                result = self._eval_silent_period(sid, tracking_id, params, now, last_post_at, post_count, remaining_seconds, market_url, brackets)
            elif stype == "tail_sweep":
                result = self._eval_tail_sweep(sid, tracking_id, params, now, post_count, brackets, market_url)
            elif stype == "settlement_no":
                result = self._eval_settlement_no(sid, tracking_id, params, now, post_count, remaining_seconds, brackets, market_url, pace)
            elif stype == "panic_fade":
                result = self._eval_panic_fade(sid, tracking_id, params, now, post_count, remaining_seconds, brackets, market_url)
            elif stype == "early_favorite_no":
                result = self._eval_early_favorite_no(
                    sid, tracking_id, params, now, post_count, remaining_seconds, brackets, market_url, period_seconds)
            else:
                continue

            if result:
                alerts.extend(result)

        return alerts

    # ── Strategy 1: Silent Period ─────────────────────────

    def _eval_silent_period(
        self, sid: str, tracking_id: str, params: dict, now: datetime,
        last_post_at: datetime | None, post_count: int, remaining_seconds: float, market_url: str,
        brackets: list[dict] | None = None,
    ) -> list[AlertCandidate]:
        silence_hours = params.get("silence_hours", 6)
        interval_min = params.get("remind_interval_minutes", 60)

        if last_post_at is None:
            return []

        silence_secs = (now - last_post_at).total_seconds()
        silence_h = silence_secs / 3600

        if silence_h < silence_hours:
            # 只清本周期的键，别的周期的节流不受影响
            self.reset_throttle(sid, tracking_id)
            return []

        key = ThrottleKey(sid, tracking_id)
        if not self._should_fire(key, interval_min, now):
            return []

        self._record_fire(key, now)
        remaining_h = remaining_seconds / 3600

        return [AlertCandidate(
            strategy_instance_id=sid,
            strategy_type="silent_period",
            tracking_id=tracking_id,
            bracket=None,
            # 回测（n=391）：沉默满 6h 之后的发推数与平时无差别，所以只报时长
            message=f"{silence_h:.1f}h since last post",
            trigger_data={
                "silence_hours": round(silence_h, 1),
                "post_count": post_count,
                "remaining_hours": round(remaining_h, 1),
                # 仅展示，不构成买入建议
                "brackets_snapshot": build_brackets_snapshot(brackets or [], post_count),
            },
            polymarket_url=market_url,
        )]

    # ── Strategy 2: Tail Sweep ────────────────────────────

    def _eval_tail_sweep(
        self, sid: str, tracking_id: str, params: dict, now: datetime,
        post_count: int, brackets: list[dict], market_url: str,
    ) -> list[AlertCandidate]:
        min_yes = params.get("min_yes_price", 99)
        alerts = []

        for b in brackets:
            lower = b.get("lower_bound", 0)
            upper = b.get("upper_bound")
            # 可成交买价优先（YES ask），缺失才回退最近成交价
            yes_ask = b.get("yes_ask")
            if yes_ask is not None:
                yes_price, price_source = yes_ask, "ask"
            else:
                yes_price, price_source = b.get("yes_price", 0), "last"

            if post_count < lower:
                continue
            if upper is not None and post_count > upper:
                continue  # 已冲破上限的区间必输，YES 价无意义
            if yes_price < min_yes:
                continue

            key = ThrottleKey(sid, tracking_id, b["bracket_range"])
            if not self._should_fire(key, None, now):
                continue

            self._record_fire(key, now)
            alerts.append(AlertCandidate(
                strategy_instance_id=sid,
                strategy_type="tail_sweep",
                tracking_id=tracking_id,
                bracket=b["bracket_range"],
                message=f"Bracket {b['bracket_range']} already passed, Yes {price_source} @ {yes_price:.1f}%",
                trigger_data={
                    "bracket": b["bracket_range"],
                    "post_count": post_count,
                    "yes_price": yes_price,
                    "price_source": price_source,
                },
                polymarket_url=b.get("polymarket_url", market_url),
                side="yes", entry_price=yes_price,
            ))

        return alerts

    # ── Strategy 3: Settlement No ─────────────────────────

    def _eval_settlement_no(
        self, sid: str, tracking_id: str, params: dict, now: datetime,
        post_count: int, remaining_seconds: float, brackets: list[dict], market_url: str,
        pace: float = 0.0,
    ) -> list[AlertCandidate]:
        remaining_hours_threshold = params.get("remaining_hours", 72)
        min_gap = params.get("min_gap", 40)
        pace_multiple = params.get("pace_multiple", 2.5)
        max_no_price = params.get("max_no_price", 99.5)
        interval_min = params.get("remind_interval_minutes", 120)

        remaining_h = remaining_seconds / 3600
        if remaining_h > remaining_hours_threshold:
            return []

        # 所需条数 ≥ 当前节奏外推的 pace_multiple 倍才算"够不着"，min_gap 仅作下限兜底。
        # 回测结论（2026-12，112 期）：线上参数 283/287、+0.12%/笔，与零无差别，胜率下限低于打平线，
        # 所以这里只报事实（差距、倍数、NO 买入价），不给买入建议。
        expected_remaining = pace * remaining_h / 24
        # 没有节奏（周期未开始或还没发推）就无从判断「够不着」。线上曾因此在短周期市场开盘前
        # 对所有下限 ≥ min_gap 的区间报信号：2026-07 起 4969 条提醒里 3622 条发生在周期开始之前。
        if expected_remaining <= 0:
            return []
        required_gap = max(min_gap, pace_multiple * expected_remaining)

        alerts = []
        for b in brackets:
            lower = b.get("lower_bound", 0)
            gap = lower - post_count
            # NO 可成交买价 = 100 − YES bid（比 outcomePrices 的最近成交价更真实）
            yes_bid = b.get("yes_bid")
            no_price = round(100 - yes_bid, 2) if yes_bid is not None else b.get("no_price", 0)

            if gap < required_gap:
                continue
            if no_price >= max_no_price:
                continue

            key = ThrottleKey(sid, tracking_id, b["bracket_range"])
            if not self._should_fire(key, interval_min, now):
                continue

            self._record_fire(key, now)
            # 实际倍数 = 差距 ÷ 节奏外推的剩余条数；节奏为 0 时没有意义
            multiple = round(gap / expected_remaining, 2) if expected_remaining > 0 else None
            alerts.append(AlertCandidate(
                strategy_instance_id=sid,
                strategy_type="settlement_no",
                tracking_id=tracking_id,
                bracket=b["bracket_range"],
                message=(f"<{remaining_h:.0f}h left, need {gap}+ more"
                         f"{f' ({multiple:.1f}× pace)' if multiple is not None else ''} — No ask {no_price:.1f}%"),
                trigger_data={
                    "bracket": b["bracket_range"],
                    "post_count": post_count,
                    "gap": gap,
                    "remaining_hours": round(remaining_h, 1),
                    "no_price": no_price,
                    "pace_multiple_actual": multiple,
                },
                polymarket_url=b.get("polymarket_url", market_url),
                side="no", entry_price=no_price,
            ))

        return alerts

    # ── Strategy 4: Panic Fade ────────────────────────────

    def _eval_panic_fade(
        self, sid: str, tracking_id: str, params: dict, now: datetime,
        post_count: int, remaining_seconds: float, brackets: list[dict], market_url: str,
    ) -> list[AlertCandidate]:
        remaining_hours_threshold = params.get("remaining_hours", 2)
        min_gap = params.get("min_gap", 50)
        min_yes_price = params.get("min_yes_price", 5)

        remaining_h = remaining_seconds / 3600
        if remaining_h > remaining_hours_threshold:
            return []

        matched_brackets = []
        for b in brackets:
            lower = b.get("lower_bound", 0)
            gap = lower - post_count
            # 用 YES bid（真实挂单）判断恐慌买盘，避免 last-trade 陈旧价误报
            yes_bid = b.get("yes_bid")
            yes_price = yes_bid if yes_bid is not None else b.get("yes_price", 0)

            if gap < min_gap:
                continue
            if yes_price < min_yes_price:
                continue

            matched_brackets.append({
                "bracket": b["bracket_range"],
                "gap": gap,
                "yes_price": yes_price,
                "polymarket_url": b.get("polymarket_url", market_url),
            })

        if not matched_brackets:
            return []

        key = ThrottleKey(sid, tracking_id)
        if not self._should_fire(key, None, now):
            return []

        self._record_fire(key, now)
        bracket_summary = "; ".join(
            f"{mb['bracket']}: need {mb['gap']}, Yes @ {mb['yes_price']:.1f}%"
            for mb in matched_brackets[:5]
        )
        return [AlertCandidate(
            strategy_instance_id=sid,
            strategy_type="panic_fade",
            tracking_id=tracking_id,
            bracket=matched_brackets[0]["bracket"],
            # 112 期回测零信号，没有任何胜率证据，所以只报事实
            message=f"<{remaining_h:.0f}h left, far brackets still priced | {bracket_summary}",
            trigger_data={
                "remaining_hours": round(remaining_h, 1),
                "post_count": post_count,
                "matched_brackets": matched_brackets,
            },
            polymarket_url=market_url,
            # 战绩只记第一个匹配区间的 NO（买价按 100 − YES 价估）
            side="no", entry_price=round(100 - matched_brackets[0]["yes_price"], 2),
        )]

    # ── Strategy 5: Early Favorite No ─────────────────────

    def _eval_early_favorite_no(
        self, sid: str, tracking_id: str, params: dict, now: datetime,
        post_count: int, remaining_seconds: float, brackets: list[dict], market_url: str,
        period_seconds: float | None,
    ) -> list[AlertCandidate]:
        """距结算还早时，中值价高的区间记一笔 NO。

        条件来自 docs/journal/2026-12-07-crossing-and-calibration.md 的假设一，
        留出样本上未复现；这里按原条件记影子战绩，默认参数不要改。
        回测只覆盖周度市场，所以用 max_period_days 排除月度市场。
        """
        min_remaining_h = params.get("min_remaining_hours", 72)
        min_mid = params.get("min_mid_price", 20)
        max_period_days = params.get("max_period_days", 8)

        if remaining_seconds / 3600 < min_remaining_h:
            return []
        if period_seconds is None or period_seconds > max_period_days * 86400:
            return []

        alerts = []
        for b in brackets:
            upper = b.get("upper_bound")
            if upper is not None and post_count > upper:
                continue
            bid, ask = b.get("yes_bid"), b.get("yes_ask")
            if bid is None or ask is None:
                continue  # 没有双边报价就没有中值，也没有可成交的 NO 价
            mid = (bid + ask) / 2
            if mid < min_mid:
                continue

            key = ThrottleKey(sid, tracking_id, b["bracket_range"])
            if not self._should_fire(key, None, now):
                continue

            self._record_fire(key, now)
            no_ask = round(100 - bid, 2)
            remaining_h = remaining_seconds / 3600
            alerts.append(AlertCandidate(
                strategy_instance_id=sid,
                strategy_type="early_favorite_no",
                tracking_id=tracking_id,
                bracket=b["bracket_range"],
                message=f"{remaining_h:.0f}h left, bracket {b['bracket_range']} mid {mid:.1f}% | No ask {no_ask:.1f}%",
                trigger_data={
                    "bracket": b["bracket_range"],
                    "post_count": post_count,
                    "remaining_hours": round(remaining_h, 1),
                    "yes_bid": bid,
                    "yes_ask": ask,
                    "mid": round(mid, 2),
                    "no_price": no_ask,
                },
                polymarket_url=b.get("polymarket_url", market_url),
                side="no",
                entry_price=no_ask,
            ))
        return alerts
