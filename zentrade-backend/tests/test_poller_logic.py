from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.xmonitor.poller import (
    MARKET_STALE_SECONDS,
    brackets_for_strategies,
    check_count_mismatch,
    global_last_post_at,
    is_market_stale,
    summarize_market_fetch,
)

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _market(age_seconds: float | None):
    m = {"brackets": [{"bracket_range": "20-39"}]}
    if age_seconds is not None:
        m["fetched_at"] = (NOW - timedelta(seconds=age_seconds)).isoformat()
    return m


def test_market_staleness():
    assert not is_market_stale(_market(60), NOW)
    assert not is_market_stale(_market(MARKET_STALE_SECONDS), NOW)
    assert is_market_stale(_market(MARKET_STALE_SECONDS + 1), NOW)
    assert is_market_stale(_market(None), NOW)  # 没有时间戳视为过期
    assert is_market_stale(None, NOW)


def test_brackets_for_strategies_drops_stale():
    assert brackets_for_strategies(_market(30), NOW) == [{"bracket_range": "20-39"}]
    assert brackets_for_strategies(_market(3600), NOW) == []
    assert brackets_for_strategies(None, NOW) == []
    assert brackets_for_strategies(_market(100), NOW, max_age_seconds=50) == []


def test_summarize_market_fetch():
    assert summarize_market_fetch(0, 0) == ("ok", None)
    assert summarize_market_fetch(3, 0) == ("ok", None)
    status, err = summarize_market_fetch(3, 1, "timeout")
    assert status == "ok" and err.startswith("1/3 markets failed")
    status, err = summarize_market_fetch(3, 3, "boom")
    assert status == "error" and "all 3" in err and "boom" in err


def test_global_last_post_at():
    a = NOW - timedelta(hours=3)
    b = NOW - timedelta(hours=1)
    fallback = NOW - timedelta(days=1)
    assert global_last_post_at({"t1": a, "t2": b, "t3": None}, fallback) == b
    assert global_last_post_at({"t1": None}, fallback) == fallback
    assert global_last_post_at({}, None) is None


def test_check_count_mismatch():
    assert check_count_mismatch(75, 75) is None
    assert check_count_mismatch(75, None) is None  # stats 缺失无法比较
    assert check_count_mismatch(74, 75) == {"api_posts": 74, "stats_total": 75}


def test_pace_per_day():
    from app.xmonitor.poller import pace_per_day

    now = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)
    assert pace_per_day(150, now - timedelta(days=3), now) == 50.0
    # 刚开盘按至少 1 小时算，避免除出天文数字
    assert pace_per_day(2, now - timedelta(minutes=5), now) == 48.0
    # 未开始 / 不知道开始时间 → 0，settlement_no 据此不评估
    assert pace_per_day(0, now + timedelta(hours=1), now) == 0.0
    assert pace_per_day(10, None, now) == 0.0


def test_push_is_gone_only_for_404_410():
    from app.xmonitor.push import is_gone

    class Resp:
        def __init__(self, code):
            self.status_code = code

    class Err(Exception):
        def __init__(self, code=None):
            self.response = Resp(code) if code else None

    assert is_gone(Err(410)) and is_gone(Err(404))
    assert not is_gone(Err(500)) and not is_gone(Err()) and not is_gone(ValueError("x"))


def test_count_contradicted_by_market():
    from app.xmonitor.poller import count_contradicted_by_market

    def b(lower, yes):
        return {"lower_bound": lower, "yes_price": yes}

    # 2026-12-07 实例：计数 63，市场把 115 以下全部定价为零
    stale = [b(40, 0.05), b(65, 0.05), b(90, 0.05), b(115, 61), b(140, 34)]
    assert count_contradicted_by_market(63, stale, 16.6)
    # 正常：紧邻计数的区间仍有价格
    assert not count_contradicted_by_market(63, [b(40, 0.5), b(65, 30), b(90, 50)], 16.6)
    # 周期早期预计还有很多条，市场中心远高于计数是正常的
    assert not count_contradicted_by_market(50, [b(200, 5), b(220, 30)], 250)
    assert not count_contradicted_by_market(63, [], 16.6)


def test_expected_remaining_posts_uses_account_baseline():
    from app.xmonitor.poller import count_contradicted_by_market, expected_remaining_posts

    now = datetime(2026, 12, 8, 17, 10, tzinfo=timezone.utc)
    start, end = now - timedelta(minutes=10), now + timedelta(days=7)
    # 2026-12-08 实例：周期刚开始计数 0，市场 ≥1¢ 的最低区间是 180
    brackets = [{"lower_bound": 160, "yes_price": 0.7}, {"lower_bound": 180, "yes_price": 1.2}]
    # 没有基线时预计剩余 0 条，门槛塌到 20 → 误报
    assert expected_remaining_posts(0, start, end, now) == 0.0
    assert count_contradicted_by_market(0, brackets, expected_remaining_posts(0, start, end, now))
    # 有近 7 天日均作基线就不再误报
    expected = expected_remaining_posts(0, start, end, now, baseline_per_day=50)
    assert expected == 350.0
    assert not count_contradicted_by_market(0, brackets, expected)
    # 本周期节奏比基线快时用本周期的
    assert expected_remaining_posts(300, now - timedelta(days=3), now + timedelta(days=1), now, 50) == 100.0
    # 周期后段剩余时间短，真落后照样能发现（2026-12-07 实例）
    late = expected_remaining_posts(63, now - timedelta(days=1, hours=14), now + timedelta(hours=9.7), now, 50)
    stale = [{"lower_bound": 90, "yes_price": 0.05}, {"lower_bound": 115, "yes_price": 61}]
    assert count_contradicted_by_market(63, stale, late)
