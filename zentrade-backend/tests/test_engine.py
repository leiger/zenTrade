from __future__ import annotations

import math

import pytest

from app.quant.engine import bootstrap_remaining_samples, poisson_range


@pytest.mark.parametrize("lam", [0.5, 12.0, 80.0, 300.0])
def test_poisson_partition_sums_to_one(lam):
    edges = [0, 20, 40, 60, 100, 150, 200, 300]
    total = sum(poisson_range(lo, hi - 1, lam) for lo, hi in zip(edges, edges[1:]))
    total += poisson_range(edges[-1], 10**9, lam)
    assert total == pytest.approx(1.0, abs=1e-9)


def test_poisson_point_mass_and_zero_lambda():
    assert poisson_range(0, 0, 2.0) == pytest.approx(math.exp(-2.0))
    assert poisson_range(0, 5, 0) == 1.0
    assert poisson_range(1, 5, 0) == 0.0


def test_poisson_mode_near_lambda():
    lam = 50.0
    near = poisson_range(45, 55, lam)
    far = poisson_range(85, 95, lam)
    assert near > far


def test_bootstrap_deterministic_and_bounded():
    days = [[1] * 24, [2] * 24, [0] * 12 + [4] * 12]
    a = bootstrap_remaining_samples(days, bj_hour_now=12, n_full_days=0, n_samples=200, seed=7)
    b = bootstrap_remaining_samples(days, bj_hour_now=12, n_full_days=0, n_samples=200, seed=7)
    assert a == b and len(a) == 200
    # 只剩今日 12:00 之后：样本取自各历史日同时段之和
    assert set(a) <= {12, 24, 48}


def test_bootstrap_full_days_add_daily_totals():
    days = [[1] * 24, [2] * 24]
    samples = bootstrap_remaining_samples(days, bj_hour_now=0, n_full_days=2, n_samples=500, seed=1)
    assert min(samples) >= 24 * 3 and max(samples) <= 48 * 3
    assert bootstrap_remaining_samples([], 0, 1) == []


# ── build_alerts：推送只报事实 ───────────────────────────

ADVICE_WORDS = ("建仓", "止盈", "换仓", "减仓", "加仓", "建议", "入场", "锁利", "追仓", "正期望")


def _bucket(label, lower, upper, bid, ask):
    return {"label": label, "lower_bound": lower, "upper_bound": upper,
            "price": (bid + ask) / 200, "best_bid": bid / 100, "best_ask": ask / 100}


@pytest.mark.parametrize("remaining_hours,current,today_count", [
    (66, 100, 2),    # 早期 + 今日偏慢
    (40, 150, 60),   # 中期 + 今日偏快
    (20, 225, 10),   # 临近结算，中心区间高价
    (6, 262, 10),    # 最后阶段，已超出中心上限附近
])
def test_build_alerts_carry_no_trading_advice(remaining_hours, current, today_count):
    from datetime import datetime, timezone

    from app.quant.engine import build_alerts

    buckets = [_bucket("200-219", 200, 219, 4, 6), _bucket("220-239", 220, 239, 76, 80),
               _bucket("240-259", 240, 259, 8, 10), _bucket("260-279", 260, 279, 2, 4)]
    alerts = build_alerts(buckets, current=current, today_count=today_count, pace=30.0,
                          remaining_hours=remaining_hours, event_slug="e",
                          now=datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc))
    assert alerts, "至少有阶段提醒"
    for a in alerts:
        text = a.title + a.detail
        assert not any(w in text for w in ADVICE_WORDS), text
        assert a.level in ("info", "warning")
