from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


StrategyType = Literal["silent_period", "tail_sweep", "settlement_no", "panic_fade", "early_favorite_no"]
# live 推送；shadow 只记战绩不推送；retired 不评估
StrategyStage = Literal["live", "shadow", "retired"]


# ── Strategy Instance ────────────────────────────────────

class StrategyInstanceCreate(BaseModel):
    strategy_type: StrategyType
    name: str
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)
    # 新建的实例先从影子开始，攒够战绩再手动转在用
    stage: StrategyStage = "shadow"


class StrategyInstanceUpdate(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    params: dict[str, Any] | None = None
    stage: StrategyStage | None = None


class StrategyInstance(BaseModel):
    id: str
    strategy_type: StrategyType
    name: str
    enabled: bool
    params: dict[str, Any]
    created_at: str
    updated_at: str
    stage: StrategyStage = "live"


class StrategyTrackRecord(BaseModel):
    """一个策略实例的信号战绩；同一 (周期, 区间) 只算最早的一笔。"""
    strategy_instance_id: str
    signals: int
    pending: int
    settled: int
    wins: int
    win_rate: float | None = None
    win_rate_lower: float | None = None      # Wilson 95% 下限
    breakeven_win_rate: float | None = None  # 平均入场价 / 100
    avg_entry_price: float | None = None
    avg_return: float | None = None
    periods: int
    loss_periods: int


# ── Alert ─────────────────────────────────────────────────

class AlertFeedback(BaseModel):
    feedback: Literal["yes", "no"]
    feedback_note: str | None = None


class MonitorAlert(BaseModel):
    id: str
    strategy_instance_id: str
    strategy_type: StrategyType
    tracking_id: str
    bracket: str | None = None
    trigger_data: dict[str, Any]
    message: str
    polymarket_url: str = ""
    feedback: str | None = None
    feedback_note: str | None = None
    created_at: str
    feedback_at: str | None = None
    push_sent: bool = False
    shadow: bool = False
    side: str | None = None
    entry_price: float | None = None
    outcome: str | None = None
    final_count: int | None = None
    settled_at: str | None = None


# ── Notes ─────────────────────────────────────────────────

class NoteCreate(BaseModel):
    title: str
    content: str = ""


class NoteUpdate(BaseModel):
    title: str | None = None
    content: str | None = None


class Note(BaseModel):
    id: str
    title: str
    content: str
    created_at: str
    updated_at: str


# ── Trade Tags (全局标签池) ───────────────────────────────

class TradeTagCreate(BaseModel):
    name: str
    color: str = "#3b82f6"


class TradeTagUpdate(BaseModel):
    name: str | None = None
    color: str | None = None


class TradeTag(BaseModel):
    id: str
    name: str
    color: str
    created_at: str


# ── Trade Records (交易记录) ──────────────────────────────

class TradeRecordCreate(BaseModel):
    tag_ids: list[str] = []
    remaining_time: str = ""
    amount: float = 0.0
    price: float = Field(default=0.0, ge=0, le=100)
    remain: int = Field(default=1, ge=1)

    @field_validator("remain", mode="before")
    @classmethod
    def normalize_remain_create(cls, v: object) -> int:
        if v is None or v == "":
            return 1
        n = int(float(str(v).strip()))
        return max(1, n)

    @field_validator("price", mode="before")
    @classmethod
    def normalize_price_create(cls, v: object) -> float:
        if v is None or v == "":
            return 0.0
        n = float(v)
        n = max(0.0, min(100.0, n))
        return round(n, 2)


class TradeRecordUpdate(BaseModel):
    tag_ids: list[str] | None = None
    remaining_time: str | None = None
    amount: float | None = None
    price: float | None = Field(default=None, ge=0, le=100)
    remain: int | None = Field(default=None, ge=1)

    @field_validator("remain", mode="before")
    @classmethod
    def normalize_remain_update(cls, v: object) -> int | None:
        if v is None or v == "":
            return None
        n = int(float(str(v).strip()))
        return max(1, n)

    @field_validator("price", mode="before")
    @classmethod
    def normalize_price_update(cls, v: object) -> float | None:
        if v is None or v == "":
            return None
        n = float(v)
        n = max(0.0, min(100.0, n))
        return round(n, 2)


class TradeRecord(BaseModel):
    id: str
    remaining_time: str
    amount: float
    price: float
    remain: int
    tags: list[TradeTag] = []
    created_at: str
    updated_at: str


# ── Push Subscription ─────────────────────────────────────

class PushSubscriptionCreate(BaseModel):
    endpoint: str
    p256dh: str
    auth: str


class PushSubscription(BaseModel):
    id: str
    endpoint: str
    p256dh: str
    auth: str
    created_at: str


# ── Monitor Status ────────────────────────────────────────

class ApiHealthStatus(BaseModel):
    xtracker: Literal["ok", "error", "unknown"] = "unknown"
    polymarket: Literal["ok", "error", "unknown"] = "unknown"
    xtracker_error: str | None = None
    polymarket_error: str | None = None
    xtracker_last_success: str | None = None
    polymarket_last_success: str | None = None


class TrackingPeriod(BaseModel):
    id: str
    title: str
    start_date: str
    end_date: str
    market_link: str | None = None
    is_active: bool
    total_posts: int = 0
    pace: int = 0
    daily_average: float = 0.0
    stats_total: int | None = None
    # 推文接口返回条数 ≠ stats.total 时为 {"api_posts", "stats_total"}
    count_mismatch: dict[str, int] | None = None


class MonitorStatus(BaseModel):
    user_handle: str = "elonmusk"
    api_health: ApiHealthStatus
    active_trackings: list[TrackingPeriod]
    current_post_count: int = 0
    last_post_at: str | None = None
    seconds_since_last_post: float | None = None


# ── Market Brackets ───────────────────────────────────────

class MarketBracket(BaseModel):
    question: str
    bracket_range: str  # e.g. "240-259"
    lower_bound: int
    upper_bound: int | None = None  # None for "580+"
    yes_price: float
    no_price: float
    volume: float = 0.0
    polymarket_url: str = ""


class MarketEvent(BaseModel):
    title: str
    slug: str
    start_date: str | None = None
    end_date: str | None = None
    polymarket_url: str = ""
    fetched_at: str | None = None  # UTC ISO，行情新鲜度判断用
    brackets: list[MarketBracket] = []


# ── WebSocket Messages ────────────────────────────────────

class WsMessage(BaseModel):
    type: Literal[
        "status_update",
        "new_post",
        "new_alert",
        "api_health_change",
        "market_update",
    ]
    data: dict[str, Any]
