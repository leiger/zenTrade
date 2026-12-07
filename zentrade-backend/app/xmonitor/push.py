"""Web Push notification service."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger("xmonitor.push")

VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_EMAIL = os.getenv("VAPID_EMAIL", "admin@zentrade.local")

TAG_MAP = {
    "silent_period": "xmonitor-silent",
    "tail_sweep": "xmonitor-tail",
    "settlement_no": "xmonitor-settle",
    "panic_fade": "xmonitor-panic",
    "early_favorite_no": "xmonitor-early-no",
    "api_health": "xmonitor-api",
    "quant": "quant-alert",
}

TTL = 1800  # 30 minutes


GONE_STATUSES = (404, 410)  # 推送服务明确表示订阅已失效


def is_gone(exc: Exception) -> bool:
    """推送服务返回 404 / 410 表示订阅已退订或过期，之后再发也不会成功。"""
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) in GONE_STATUSES


async def _send_to_all(subscriptions: list[dict[str, Any]], payload: str) -> None:
    try:
        from pywebpush import webpush
    except ImportError:
        logger.error("pywebpush not installed")
        return

    gone: list[str] = []
    for sub in subscriptions:
        try:
            webpush(
                subscription_info={
                    "endpoint": sub["endpoint"],
                    "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                },
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": f"mailto:{VAPID_EMAIL}"},
                ttl=TTL,
            )
        except Exception as e:
            if is_gone(e):
                gone.append(sub["endpoint"])
            else:
                logger.warning("Push failed for endpoint %s: %s", sub["endpoint"][:50], e)
    if gone:
        await _remove_gone(gone)


async def _remove_gone(endpoints: list[str]) -> None:
    """删掉已失效的订阅：留着只会每次推送都失败，前端也无从知道需要重新订阅。"""
    from .database import delete_push_subscription, get_db

    db = await get_db()
    try:
        for endpoint in endpoints:
            await delete_push_subscription(db, endpoint)
            logger.warning("Removed expired push subscription %s", endpoint[:50])
    finally:
        await db.close()


async def send_push_notification(
    subscriptions: list[dict[str, Any]],
    alert_id: str,
    strategy_type: str,
    strategy_name: str,
    message: str,
    polymarket_url: str = "",
):
    """Send push notification to all subscriptions. Uses tag to collapse same-type notifications."""
    if not VAPID_PRIVATE_KEY:
        logger.warning("VAPID_PRIVATE_KEY not configured, skipping push")
        return

    payload = json.dumps({
        "alert_id": alert_id,
        "strategy_type": strategy_type,
        "strategy_name": strategy_name,
        "message": message,
        "polymarket_url": polymarket_url,
        "tag": TAG_MAP.get(strategy_type, "xmonitor"),
    })

    await _send_to_all(subscriptions, payload)


async def send_api_health_push(
    subscriptions: list[dict[str, Any]],
    api_name: str,
    status: str,
    message: str,
):
    """Send API health change notification."""
    if not VAPID_PRIVATE_KEY:
        return

    payload = json.dumps({
        "alert_id": "",
        "strategy_type": "api_health",
        "strategy_name": f"API Health: {api_name}",
        "message": message,
        "tag": TAG_MAP["api_health"],
    })

    await _send_to_all(subscriptions, payload)


def get_vapid_public_key() -> str:
    return VAPID_PUBLIC_KEY
