"""REST API and WebSocket routes for X Monitor."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect

from app.database import get_db
from app.xmonitor import database as xdb
from app.xmonitor.models import (
    AlertFeedback,
    MonitorAlert,
    Note,
    NoteCreate,
    NoteUpdate,
    PushSubscriptionCreate,
    StrategyInstance,
    StrategyInstanceCreate,
    StrategyInstanceUpdate,
    StrategyTrackRecord,
    TradeTag,
    TradeTagCreate,
    TradeTagUpdate,
    TradeRecord,
    TradeRecordCreate,
    TradeRecordUpdate,
)
from app.xmonitor.poller import poller
from app.xmonitor.push import get_vapid_public_key

logger = logging.getLogger("xmonitor.router")

router = APIRouter(prefix="/xmonitor", tags=["xmonitor"])


# ── Monitor Status ────────────────────────────────────────

@router.get("/status")
async def get_status():
    """Current monitoring status including post count, timing, API health."""
    return poller._build_status_data()


@router.post("/refresh", status_code=200)
async def manual_refresh():
    """Manually trigger an immediate data refresh."""
    await poller.manual_refresh()
    return poller._build_status_data()

@router.get("/trackings/history")
async def get_historical_trackings_api():
    """Get past trackings that have associated alerts."""
    from app.xmonitor.database import get_historical_trackings
    db = await get_db()
    try:
        return await get_historical_trackings(db)
    finally:
        await db.close()


@router.get("/posts")
async def get_posts(tracking_id: Optional[str] = Query(None)):
    """Recent posts from the tracked user for a specific tracking period."""
    if tracking_id and tracking_id in poller.tracking_posts:
        return poller.tracking_posts[tracking_id]
    soonest = poller._get_soonest_tracking()
    if soonest:
        return poller.tracking_posts.get(soonest.get("id", ""), [])
    return []


@router.get("/markets")
async def get_markets():
    """Active market events with bracket prices."""
    return poller.market_data


@router.get("/tracking/{tracking_id}")
async def get_tracking(tracking_id: str):
    """Detailed stats for a specific tracking period."""
    from app.xmonitor.clients import xtracker_get_tracking
    try:
        data = await xtracker_get_tracking(tracking_id)
        return data
    except Exception as e:
        raise HTTPException(502, f"Failed to fetch tracking: {e}")


# ── Strategy CRUD ─────────────────────────────────────────

@router.get("/strategies", response_model=list[StrategyInstance])
async def list_strategies():
    db = await get_db()
    try:
        return await xdb.list_strategies(db)
    finally:
        await db.close()


@router.get("/strategies/track-record", response_model=list[StrategyTrackRecord])
async def get_track_record():
    db = await get_db()
    try:
        return await xdb.get_track_record(db)
    finally:
        await db.close()


@router.post("/strategies", response_model=StrategyInstance, status_code=201)
async def create_strategy(body: StrategyInstanceCreate):
    db = await get_db()
    try:
        return await xdb.create_strategy(db, body.strategy_type, body.name, body.enabled, body.params, body.stage)
    finally:
        await db.close()


@router.put("/strategies/{strategy_id}", response_model=StrategyInstance)
async def update_strategy(strategy_id: str, body: StrategyInstanceUpdate):
    db = await get_db()
    try:
        result = await xdb.update_strategy(db, strategy_id, body.name, body.enabled, body.params, body.stage)
        if not result:
            raise HTTPException(404, "Strategy not found")
        if body.enabled is False or body.stage == "retired":
            poller.engine.reset_all_for_strategy(strategy_id)
        return result
    finally:
        await db.close()


@router.delete("/strategies/{strategy_id}", status_code=204)
async def delete_strategy(strategy_id: str):
    db = await get_db()
    try:
        deleted = await xdb.delete_strategy(db, strategy_id)
        if not deleted:
            raise HTTPException(404, "Strategy not found")
        poller.engine.reset_all_for_strategy(strategy_id)
    finally:
        await db.close()


# ── Notes CRUD ────────────────────────────────────────────

@router.get("/notes", response_model=list[Note])
async def list_notes():
    db = await get_db()
    try:
        return await xdb.list_notes(db)
    finally:
        await db.close()


@router.post("/notes", response_model=Note, status_code=201)
async def create_note(body: NoteCreate):
    db = await get_db()
    try:
        return await xdb.create_note(db, body.title, body.content)
    finally:
        await db.close()


@router.put("/notes/{note_id}", response_model=Note)
async def update_note(note_id: str, body: NoteUpdate):
    db = await get_db()
    try:
        result = await xdb.update_note(db, note_id, body.title, body.content)
        if not result:
            raise HTTPException(404, "Note not found")
        return result
    finally:
        await db.close()


@router.delete("/notes/{note_id}", status_code=204)
async def delete_note(note_id: str):
    db = await get_db()
    try:
        deleted = await xdb.delete_note(db, note_id)
        if not deleted:
            raise HTTPException(404, "Note not found")
    finally:
        await db.close()


# ── Trade Tags CRUD ───────────────────────────────────────

@router.get("/trade-tags", response_model=list[TradeTag])
async def list_trade_tags():
    db = await get_db()
    try:
        return await xdb.list_trade_tags(db)
    finally:
        await db.close()


@router.post("/trade-tags", response_model=TradeTag, status_code=201)
async def create_trade_tag(body: TradeTagCreate):
    db = await get_db()
    try:
        return await xdb.create_trade_tag(db, body.name, body.color)
    finally:
        await db.close()


@router.put("/trade-tags/{tag_id}", response_model=TradeTag)
async def update_trade_tag(tag_id: str, body: TradeTagUpdate):
    db = await get_db()
    try:
        result = await xdb.update_trade_tag(db, tag_id, body.name, body.color)
        if not result:
            raise HTTPException(404, "Trade tag not found")
        return result
    finally:
        await db.close()


@router.delete("/trade-tags/{tag_id}", status_code=204)
async def delete_trade_tag(tag_id: str):
    db = await get_db()
    try:
        deleted = await xdb.delete_trade_tag(db, tag_id)
        if not deleted:
            raise HTTPException(404, "Trade tag not found")
    finally:
        await db.close()


# ── Trade Records CRUD ────────────────────────────────────

@router.get("/trade-records", response_model=list[TradeRecord])
async def list_trade_records(tag_id: Optional[str] = Query(None)):
    db = await get_db()
    try:
        return await xdb.list_trade_records(db, tag_id=tag_id)
    finally:
        await db.close()


@router.post("/trade-records", response_model=TradeRecord, status_code=201)
async def create_trade_record(body: TradeRecordCreate):
    db = await get_db()
    try:
        return await xdb.create_trade_record(
            db, body.tag_ids, body.remaining_time, body.amount, body.price, body.remain
        )
    finally:
        await db.close()


@router.put("/trade-records/{record_id}", response_model=TradeRecord)
async def update_trade_record(record_id: str, body: TradeRecordUpdate):
    db = await get_db()
    try:
        result = await xdb.update_trade_record(
            db,
            record_id,
            body.tag_ids,
            body.remaining_time,
            body.amount,
            body.price,
            body.remain,
        )
        if not result:
            raise HTTPException(404, "Trade record not found")
        return result
    finally:
        await db.close()


@router.delete("/trade-records/{record_id}", status_code=204)
async def delete_trade_record(record_id: str):
    db = await get_db()
    try:
        deleted = await xdb.delete_trade_record(db, record_id)
        if not deleted:
            raise HTTPException(404, "Trade record not found")
    finally:
        await db.close()


# ── Alerts ────────────────────────────────────────────────

@router.get("/alerts", response_model=list[MonitorAlert])
async def get_alerts(
    strategy_type: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0),
    shadow: bool = Query(False, description="true 只返回影子信号，false 只返回推送过的提醒"),
):
    db = await get_db()
    try:
        return await xdb.list_alerts(db, strategy_type=strategy_type, limit=limit, offset=offset, shadow=shadow)
    finally:
        await db.close()


@router.post("/alerts/{alert_id}/feedback", response_model=MonitorAlert)
async def post_alert_feedback(alert_id: str, body: AlertFeedback):
    db = await get_db()
    try:
        result = await xdb.update_alert_feedback(db, alert_id, body.feedback, body.feedback_note)
        if not result:
            raise HTTPException(404, "Alert not found")
        return result
    finally:
        await db.close()


# ── Push Subscriptions ────────────────────────────────────

@router.get("/push/vapid-key")
async def get_vapid_key():
    key = get_vapid_public_key()
    if not key:
        raise HTTPException(503, "VAPID key not configured")
    return {"public_key": key}


@router.post("/push/subscribe", status_code=201)
async def subscribe_push(body: PushSubscriptionCreate):
    db = await get_db()
    try:
        return await xdb.save_push_subscription(db, body.endpoint, body.p256dh, body.auth)
    finally:
        await db.close()


@router.delete("/push/subscribe", status_code=204)
async def unsubscribe_push(endpoint: str = Query(...)):
    db = await get_db()
    try:
        deleted = await xdb.delete_push_subscription(db, endpoint)
        if not deleted:
            raise HTTPException(404, "Subscription not found")
    finally:
        await db.close()


@router.get("/posts/history")
async def get_post_history(
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
):
    """Paginated historical posts."""
    from app.xmonitor.database import get_historical_posts
    db = await get_db()
    try:
        return await get_historical_posts(db, limit, offset, start_date, end_date)
    finally:
        await db.close()


@router.get("/posts/stats")
async def get_post_stats(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
):
    """Day-of-week × hour activity matrix from historical posts."""
    from app.xmonitor.database import get_post_activity_matrix
    db = await get_db()
    try:
        return await get_post_activity_matrix(db, start_date, end_date)
    finally:
        await db.close()


@router.post("/import-tweets")
async def import_musk_tweets():
    """Fetch all available tweets for Elon Musk and store them in the DB."""
    from app.xmonitor.clients import xtracker_get_posts
    from app.xmonitor.database import save_historical_posts
    try:
        posts = await xtracker_get_posts(handle="elonmusk")
        db = await get_db()
        try:
            count = await save_historical_posts(db, posts)
            return {"status": "ok", "imported": count}
        finally:
            await db.close()
    except Exception as e:
        logger.error(f"Failed to import tweets: {e}")
        raise HTTPException(502, f"Import failed: {e}")


# ── WebSocket ─────────────────────────────────────────────

@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    poller.register_ws(websocket)
    logger.info("WebSocket client connected")
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        poller.unregister_ws(websocket)
        logger.info("WebSocket client disconnected")

