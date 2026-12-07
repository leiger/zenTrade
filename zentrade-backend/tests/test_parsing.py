from __future__ import annotations

import pytest

from app.quant.clients import parse_bucket_label, parse_event_buckets
from app.xmonitor.clients import parse_brackets


@pytest.mark.parametrize(
    "label,expected",
    [
        ("<40", (0, 39)),
        ("＜90", (0, 89)),
        ("40-64", (40, 64)),
        ("90–109", (90, 109)),
        ("240+", (240, None)),
        ("≥250", (250, None)),
        ("1,000-1,019", (1000, 1019)),
        ("garbage", (0, None)),
    ],
)
def test_parse_bucket_label(label, expected):
    assert parse_bucket_label(label) == expected


def test_parse_brackets_prefers_group_title_and_sorts():
    event = {
        "slug": "elon-tweets-x",
        "markets": [
            {"groupItemTitle": "240+", "question": "q", "outcomePrices": '["0.01","0.99"]',
             "bestBid": 0.005, "bestAsk": 0.012},
            {"groupItemTitle": "<40", "question": "q", "outcomePrices": '["0.2","0.8"]'},
            # 无 groupItemTitle 时从 question 回退解析
            {"question": "Will Elon tweet 40-64 times?", "outcomePrices": ["0.5", "0.5"],
             "bestBid": 0.48, "bestAsk": 0.52},
        ],
    }
    brackets = parse_brackets(event)
    assert [b["bracket_range"] for b in brackets] == ["<40", "40-64", "240+"]
    lt40, mid, top = brackets
    assert (lt40["lower_bound"], lt40["upper_bound"]) == (0, 39)
    assert lt40["yes_price"] == 20.0 and lt40["no_price"] == 80.0
    assert lt40["yes_bid"] is None and lt40["yes_ask"] is None
    assert (mid["yes_bid"], mid["yes_ask"]) == (48.0, 52.0)
    assert top["upper_bound"] is None and top["yes_ask"] == 1.2
    assert top["polymarket_url"] == "https://polymarket.com/event/elon-tweets-x"


def test_parse_brackets_bad_prices_fall_back_to_zero():
    brackets = parse_brackets({"markets": [{"groupItemTitle": "20-39", "outcomePrices": "not json"}]})
    assert brackets[0]["yes_price"] == 0 and brackets[0]["no_price"] == 0


def test_parse_event_buckets_token_id():
    event = {"markets": [{"id": 7, "groupItemTitle": "20-39", "bestBid": 0.1, "bestAsk": 0.12,
                          "clobTokenIds": '["111", "222"]'}]}
    (b,) = parse_event_buckets(event)
    assert b["clob_token_id"] == "111"
    assert b["market_id"] == "7"
    assert (b["best_bid"], b["best_ask"]) == (0.1, 0.12)
