"""信号战绩：结算后给每条带方向的提醒记输赢，并按策略实例汇总。

规则见 docs/reference/strategy-registry.md。这里全是纯函数，不碰库、不联网。
"""

from __future__ import annotations

import math
from typing import Any

from app.quant.clients import parse_bucket_label


def settle_outcome(bracket: str | None, side: str | None, final_count: int) -> str | None:
    """区间 + 方向 + 最终条数 → 'win' / 'loss'；区间解析不了或没有方向时返回 None。"""
    if not bracket or side not in ("yes", "no"):
        return None
    lower, upper = parse_bucket_label(bracket)
    if lower == 0 and upper is None:
        return None  # parse_bucket_label 的「解析失败」返回值
    hit = lower <= final_count and (upper is None or final_count <= upper)
    return "win" if hit == (side == "yes") else "loss"


def wilson_lower_bound(wins: int, n: int, z: float = 1.96) -> float | None:
    """胜率的 Wilson 95% 下限。全胜的小样本下限也远低于 100%，正好用来防「28/28」式的误判。"""
    if n <= 0:
        return None
    p = wins / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


def summarize_track_record(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按策略实例汇总。

    同一 (周期, 区间) 重复提醒只算最早的一笔——之后的几笔是同一个判断，不是新的检验。
    rows: {strategy_instance_id, tracking_id, bracket, side, entry_price, outcome, created_at}
    """
    first: dict[tuple, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda x: x["created_at"]):
        if r.get("side") is None or r.get("entry_price") is None:
            continue
        first.setdefault((r["strategy_instance_id"], r["tracking_id"], r["bracket"]), r)

    by_instance: dict[str, list[dict[str, Any]]] = {}
    for r in first.values():
        by_instance.setdefault(r["strategy_instance_id"], []).append(r)

    out = []
    for sid, signals in by_instance.items():
        settled = [s for s in signals if s.get("outcome") in ("win", "loss")]
        wins = sum(1 for s in settled if s["outcome"] == "win")
        # 每笔收益率：赢 = (100 − 入场价) / 入场价，输 = −100%
        returns = [((100 - s["entry_price"]) / s["entry_price"] if s["outcome"] == "win" else -1.0)
                   for s in settled if s["entry_price"] > 0]
        periods = {s["tracking_id"] for s in settled}
        loss_periods = {s["tracking_id"] for s in settled if s["outcome"] == "loss"}
        avg_entry = sum(s["entry_price"] for s in settled) / len(settled) if settled else None
        out.append({
            "strategy_instance_id": sid,
            "signals": len(signals),
            "pending": len(signals) - len(settled),
            "settled": len(settled),
            "wins": wins,
            "win_rate": wins / len(settled) if settled else None,
            "win_rate_lower": wilson_lower_bound(wins, len(settled)),
            # 打平胜率 = 平均入场价（¢）/ 100
            "breakeven_win_rate": avg_entry / 100 if avg_entry is not None else None,
            "avg_entry_price": round(avg_entry, 2) if avg_entry is not None else None,
            "avg_return": sum(returns) / len(returns) if returns else None,
            "periods": len(periods),
            "loss_periods": len(loss_periods),
        })
    return out
