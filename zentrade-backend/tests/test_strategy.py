from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.xmonitor.strategy import StrategyEngine, ThrottleKey, build_brackets_snapshot

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _b(label, lower, upper, yes_price=0.0, yes_bid=None, yes_ask=None, no_price=None):
    return {
        "bracket_range": label, "lower_bound": lower, "upper_bound": upper,
        "yes_price": yes_price, "no_price": 100 - yes_price if no_price is None else no_price,
        "yes_bid": yes_bid, "yes_ask": yes_ask, "polymarket_url": "u",
    }


def _strat(stype, sid=None, **params):
    return {"id": sid or f"s-{stype}", "strategy_type": stype, "enabled": True, "params": params}


def _eval(engine, strategies, **kw):
    args = dict(tracking_id="t1", post_count=100, last_post_at=None, remaining_seconds=100 * 3600,
                brackets=[], market_url="m", pace=0.0, now=NOW)
    args.update(kw)
    return engine.evaluate(strategies=strategies, **args)


# ── silent_period ────────────────────────────────────────

def test_silent_period_fires_and_throttles():
    eng = StrategyEngine()
    s = [_strat("silent_period", silence_hours=6, remind_interval_minutes=60)]
    brackets = [_b("80-99", 80, 99, yes_bid=10, yes_ask=11), _b("100-119", 100, 119, yes_bid=30, yes_ask=32),
                _b("120-139", 120, 139, yes_bid=20, yes_ask=22), _b("140-159", 140, 159, yes_bid=5, yes_ask=6)]
    out = _eval(eng, s, last_post_at=NOW - timedelta(hours=7), brackets=brackets)
    assert len(out) == 1
    snap = out[0].trigger_data["brackets_snapshot"]
    assert [x["bracket"] for x in snap] == ["100-119", "120-139", "140-159"]
    assert snap[0] == {"bracket": "100-119", "yes_bid": 30, "yes_ask": 32}
    # 间隔内不重复
    assert _eval(eng, s, last_post_at=NOW - timedelta(hours=7), now=NOW + timedelta(minutes=30)) == []
    # 间隔到了再提醒
    assert len(_eval(eng, s, last_post_at=NOW - timedelta(hours=7), now=NOW + timedelta(minutes=61))) == 1


def test_silent_period_no_fire_below_threshold_or_unknown():
    eng = StrategyEngine()
    s = [_strat("silent_period", silence_hours=6)]
    assert _eval(eng, s, last_post_at=NOW - timedelta(hours=5)) == []
    assert _eval(eng, s, last_post_at=None) == []


def test_silent_reset_only_clears_own_tracking():
    eng = StrategyEngine()
    s = [_strat("silent_period", silence_hours=6, remind_interval_minutes=60)]
    silent = NOW - timedelta(hours=7)
    assert len(_eval(eng, s, tracking_id="t1", last_post_at=silent)) == 1
    assert len(_eval(eng, s, tracking_id="t2", last_post_at=silent)) == 1
    # t1 沉默结束 → 只清 t1 的键
    _eval(eng, s, tracking_id="t1", last_post_at=NOW - timedelta(hours=1))
    assert ThrottleKey("s-silent_period", "t1") not in eng._throttles
    assert ThrottleKey("s-silent_period", "t2") in eng._throttles
    assert _eval(eng, s, tracking_id="t2", last_post_at=silent, now=NOW + timedelta(minutes=10)) == []


# ── tail_sweep ───────────────────────────────────────────

def test_tail_sweep_uses_ask_when_present():
    eng = StrategyEngine()
    s = [_strat("tail_sweep", min_yes_price=99)]
    # last 99.5 但 ask 只有 98 → 不触发（以可成交价为准）
    assert _eval(eng, s, post_count=100, brackets=[_b("100-119", 100, 119, yes_price=99.5, yes_ask=98)]) == []
    out = _eval(eng, s, post_count=100, brackets=[_b("100-119", 100, 119, yes_price=97, yes_ask=99.3)])
    assert len(out) == 1
    assert out[0].trigger_data["price_source"] == "ask"
    assert out[0].trigger_data["yes_price"] == 99.3
    assert "ask" in out[0].message


def test_tail_sweep_falls_back_to_last_and_fires_once():
    eng = StrategyEngine()
    s = [_strat("tail_sweep", min_yes_price=99)]
    brackets = [_b("100-119", 100, 119, yes_price=99.4)]
    out = _eval(eng, s, post_count=105, brackets=brackets)
    assert len(out) == 1 and out[0].trigger_data["price_source"] == "last"
    # interval=None → 每键只发一次
    assert _eval(eng, s, post_count=105, brackets=brackets, now=NOW + timedelta(days=3)) == []


def test_tail_sweep_skips_not_reached_or_overshot():
    eng = StrategyEngine()
    s = [_strat("tail_sweep", min_yes_price=99)]
    assert _eval(eng, s, post_count=90, brackets=[_b("100-119", 100, 119, yes_ask=99.5)]) == []
    assert _eval(eng, s, post_count=130, brackets=[_b("100-119", 100, 119, yes_ask=99.5)]) == []


# ── settlement_no ────────────────────────────────────────

def test_settlement_no_dynamic_gap():
    eng = StrategyEngine()
    s = [_strat("settlement_no", remaining_hours=72, min_gap=40, pace_multiple=2.5,
                max_no_price=99.5, remind_interval_minutes=120)]
    # 剩 24h，节奏 40/天 → 外推 40，所需 gap = max(40, 100) = 100
    brackets = [_b("180-199", 180, 199, yes_bid=3), _b("220-239", 220, 239, yes_bid=2)]
    out = _eval(eng, s, post_count=100, remaining_seconds=24 * 3600, pace=40, brackets=brackets)
    assert [a.bracket for a in out] == ["220-239"]  # gap 80 不够，gap 120 够
    assert out[0].trigger_data["no_price"] == 98.0
    assert out[0].trigger_data["pace_multiple_actual"] == 3.0  # gap 120 ÷ 外推 40
    assert "buy" not in out[0].message.lower() and "3.0× pace" in out[0].message


def test_settlement_no_respects_remaining_and_price_cap():
    eng = StrategyEngine()
    s = [_strat("settlement_no", remaining_hours=72, min_gap=40, max_no_price=99.5)]
    far = [_b("300-319", 300, 319, yes_bid=1)]
    assert _eval(eng, s, post_count=100, remaining_seconds=100 * 3600, brackets=far) == []
    pricey = [_b("300-319", 300, 319, yes_bid=0.2)]  # NO = 99.8 ≥ 99.5
    assert _eval(eng, s, post_count=100, remaining_seconds=24 * 3600, brackets=pricey) == []


# ── panic_fade ───────────────────────────────────────────

def test_panic_fade_fires_once():
    eng = StrategyEngine()
    s = [_strat("panic_fade", remaining_hours=2, min_gap=50, min_yes_price=5)]
    brackets = [_b("200-219", 200, 219, yes_bid=8), _b("120-139", 120, 139, yes_bid=40)]
    out = _eval(eng, s, post_count=100, remaining_seconds=3600, brackets=brackets)
    assert len(out) == 1
    assert [m["bracket"] for m in out[0].trigger_data["matched_brackets"]] == ["200-219"]
    assert _eval(eng, s, post_count=100, remaining_seconds=3000, brackets=brackets) == []


def test_panic_fade_no_fire():
    eng = StrategyEngine()
    s = [_strat("panic_fade", remaining_hours=2, min_gap=50, min_yes_price=5)]
    brackets = [_b("200-219", 200, 219, yes_bid=3)]
    assert _eval(eng, s, post_count=100, remaining_seconds=3600, brackets=brackets) == []
    assert _eval(eng, s, post_count=100, remaining_seconds=5 * 3600,
                 brackets=[_b("200-219", 200, 219, yes_bid=30)]) == []


def test_empty_brackets_skip_price_strategies_but_not_silent():
    eng = StrategyEngine()
    s = [_strat("silent_period", silence_hours=6), _strat("tail_sweep"), _strat("settlement_no"),
         _strat("panic_fade")]
    out = _eval(eng, s, last_post_at=NOW - timedelta(hours=8), remaining_seconds=3600, brackets=[])
    assert [a.strategy_type for a in out] == ["silent_period"]


def test_disabled_strategy_skipped():
    eng = StrategyEngine()
    s = [dict(_strat("silent_period", silence_hours=1), enabled=False)]
    assert _eval(eng, s, last_post_at=NOW - timedelta(hours=8)) == []


# ── 节流灌回 ─────────────────────────────────────────────

def test_seed_preserves_fire_once_semantics():
    eng = StrategyEngine()
    eng.seed_throttles([{
        "strategy_instance_id": "s-tail_sweep", "strategy_type": "tail_sweep", "tracking_id": "t1",
        "bracket": "100-119", "last_alert_at": "2026-12-01T00:00:00+00:00", "alert_count": 1,
    }])
    s = [_strat("tail_sweep", min_yes_price=99)]
    brackets = [_b("100-119", 100, 119, yes_ask=99.5)]
    # 已灌回的键（几天前发过）重启后不再发
    assert _eval(eng, s, post_count=110, brackets=brackets) == []
    # 别的周期同一区间不受影响
    assert len(_eval(eng, s, tracking_id="t2", post_count=110, brackets=brackets)) == 1


def test_seed_merges_unbracketed_keys_and_respects_interval():
    eng = StrategyEngine()
    eng.seed_throttles([
        {"strategy_instance_id": "s-panic_fade", "strategy_type": "panic_fade", "tracking_id": "t1",
         "bracket": "200-219", "last_alert_at": "2026-12-05T00:00:00+00:00", "alert_count": 1},
        {"strategy_instance_id": "s-panic_fade", "strategy_type": "panic_fade", "tracking_id": "t1",
         "bracket": "220-239", "last_alert_at": "2026-12-05T01:00:00Z", "alert_count": 2},
        {"strategy_instance_id": "s-silent_period", "strategy_type": "silent_period", "tracking_id": "t1",
         "bracket": None, "last_alert_at": (NOW - timedelta(minutes=20)).isoformat(), "alert_count": 3},
    ])
    state = eng._throttles[ThrottleKey("s-panic_fade", "t1", None)]
    assert state.alert_count == 3
    assert state.last_alert_at == datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)

    panic = [_strat("panic_fade", remaining_hours=2, min_gap=50, min_yes_price=5)]
    assert _eval(eng, panic, post_count=100, remaining_seconds=3600,
                 brackets=[_b("200-219", 200, 219, yes_bid=8)]) == []

    silent = [_strat("silent_period", silence_hours=6, remind_interval_minutes=60)]
    assert _eval(eng, silent, last_post_at=NOW - timedelta(hours=8)) == []
    assert len(_eval(eng, silent, last_post_at=NOW - timedelta(hours=8), now=NOW + timedelta(minutes=41))) == 1


def test_build_brackets_snapshot_edges():
    brackets = [_b("<20", 0, 19, yes_bid=1, yes_ask=2), _b("20-39", 20, 39), _b("40+", 40, None)]
    assert [x["bracket"] for x in build_brackets_snapshot(brackets, 45)] == ["40+"]
    assert [x["bracket"] for x in build_brackets_snapshot(brackets, 5)] == ["<20", "20-39", "40+"]
    assert build_brackets_snapshot([], 5) == []


def test_messages_carry_no_trading_advice():
    eng = StrategyEngine()
    s = [_strat("silent_period", silence_hours=6), _strat("panic_fade", remaining_hours=2, min_gap=50, min_yes_price=5)]
    out = _eval(eng, s, post_count=100, remaining_seconds=3600, last_post_at=NOW - timedelta(hours=7),
                brackets=[_b("200-219", 200, 219, yes_bid=8)])
    assert sorted(a.strategy_type for a in out) == ["panic_fade", "silent_period"]
    for a in out:
        assert "buy" not in a.message.lower() and "burst" not in a.message.lower()


def test_retired_stage_not_evaluated_and_side_recorded():
    eng = StrategyEngine()
    brackets = [_b("80-99", 80, 99, yes_ask=99.5), _b("100-119", 100, 119, yes_ask=99.6)]
    retired = [dict(_strat("tail_sweep"), stage="retired")]
    assert _eval(eng, retired, post_count=105, brackets=brackets) == []
    out = _eval(eng, [dict(_strat("tail_sweep"), stage="shadow")], post_count=105, brackets=brackets)
    assert [(a.bracket, a.side, a.entry_price) for a in out] == [("100-119", "yes", 99.6)]


def test_settlement_no_needs_pace():
    # 线上 bug 回归：节奏为 0（周期未开始 / 尚无推文）时，不能退化成「差距 ≥ min_gap 就报」
    eng = StrategyEngine()
    s = [_strat("settlement_no", remaining_hours=72, min_gap=40, pace_multiple=2.5, max_no_price=99.5)]
    brackets = [_b("40-64", 40, 64, yes_bid=50), _b("65-89", 65, 89, yes_bid=20)]
    assert _eval(eng, s, post_count=0, remaining_seconds=72 * 3600, brackets=brackets, pace=0.0) == []
    out = _eval(eng, s, post_count=0, remaining_seconds=24 * 3600, brackets=brackets, pace=10.0)
    assert [a.bracket for a in out] == ["40-64", "65-89"]


# ── early_favorite_no ────────────────────────────────────

WEEK = 7 * 86400


def test_early_favorite_no_fires_once_on_high_mid_bracket():
    engine = StrategyEngine()
    strategies = [_strat("early_favorite_no", min_remaining_hours=72, min_mid_price=20, max_period_days=8)]
    brackets = [
        _b("200-219", 200, 219, yes_bid=24, yes_ask=26),   # 中值 25 → 触发
        _b("220-239", 220, 239, yes_bid=18, yes_ask=20),   # 中值 19 → 不触发
        _b("240-259", 240, 259, yes_ask=30),               # 没有 bid → 不触发
        _b("80-99", 80, 99, yes_bid=40, yes_ask=42),       # 已越线 → 不触发
    ]
    out = _eval(engine, strategies, brackets=brackets, remaining_seconds=96 * 3600, period_seconds=WEEK)
    assert [c.bracket for c in out] == ["200-219"]
    assert out[0].side == "no" and out[0].entry_price == 76
    # 同一区间不重复记
    assert _eval(engine, strategies, brackets=brackets, remaining_seconds=95 * 3600, period_seconds=WEEK) == []


def test_early_favorite_no_respects_time_and_period_length():
    strategies = [_strat("early_favorite_no")]
    brackets = [_b("200-219", 200, 219, yes_bid=24, yes_ask=26)]
    # 距结算不足 72h
    assert _eval(StrategyEngine(), strategies, brackets=brackets, remaining_seconds=71 * 3600, period_seconds=WEEK) == []
    # 月度市场、周期长度未知：都不在回测范围内
    assert _eval(StrategyEngine(), strategies, brackets=brackets, remaining_seconds=96 * 3600, period_seconds=30 * 86400) == []
    assert _eval(StrategyEngine(), strategies, brackets=brackets, remaining_seconds=96 * 3600) == []
