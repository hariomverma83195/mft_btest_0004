"""
Admin analytics — real time-bucketed usage series and top-businesses
ranking, plus the superadmin database cleanup utility. See backend.todo
items #3, #4, #7.
"""
from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Body
from pydantic import BaseModel

from database import get_database
from routers.admin import require_staff, require_superadmin

router = APIRouter(prefix="/api/admin", tags=["Admin — Analytics"])

_RANGE_DELTAS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}

_GRANULARITY_SECONDS = {"minute": 60, "hour": 3600, "day": 86400}
_GRANULARITY_UNIT = {"minute": "minute", "hour": "hour", "day": "day"}


async def _bucketed_series(match_filter: dict, granularity: str, range_: str) -> dict:
    if granularity not in _GRANULARITY_SECONDS:
        raise HTTPException(status_code=400, detail=f"Invalid granularity '{granularity}'")
    if range_ not in _RANGE_DELTAS:
        raise HTTPException(status_code=400, detail=f"Invalid range '{range_}'")

    db = get_database()
    now = datetime.utcnow()
    start = now - _RANGE_DELTAS[range_]
    bucket_seconds = _GRANULARITY_SECONDS[granularity]

    pipeline = [
        {"$match": {**match_filter, "timestamp": {"$gte": start, "$lte": now}}},
        {"$group": {
            "_id": {"$dateTrunc": {"date": "$timestamp", "unit": _GRANULARITY_UNIT[granularity]}},
            "calls": {"$sum": 1},
        }},
    ]
    counts = {}
    async for row in db.usage_logs.aggregate(pipeline):
        counts[row["_id"]] = row["calls"]

    # Zero-fill every bucket across the range so the frontend gets a
    # continuous series instead of gaps where nothing happened.
    buckets = []
    cursor = start.replace(microsecond=0)
    if granularity == "minute":
        cursor = cursor.replace(second=0)
    elif granularity == "hour":
        cursor = cursor.replace(minute=0, second=0)
    else:
        cursor = cursor.replace(hour=0, minute=0, second=0)

    step = timedelta(seconds=bucket_seconds)
    while cursor <= now:
        buckets.append({"timestamp": cursor.isoformat() + "Z", "calls": counts.get(cursor, 0)})
        cursor += step

    return {"granularity": granularity, "buckets": buckets}


@router.get("/analytics/usage-timeseries")
async def usage_timeseries(
    granularity: Literal["minute", "hour", "day"] = Query("hour"),
    range: Literal["1h", "24h", "7d", "30d"] = Query("24h"),
    current_user: dict = Depends(require_staff),
):
    return await _bucketed_series({}, granularity, range)


@router.get("/analytics/top-businesses")
async def top_businesses(
    metric: Literal["calls", "revenue"] = Query("calls"),
    period: Literal["today", "week", "month", "all"] = Query("all"),
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(require_staff),
):
    db = get_database()

    if period == "all":
        sort_field = "total_calls" if metric == "calls" else "total_spent"
        key_docs = await db.business_api_keys.find({}).sort(sort_field, -1).limit(limit).to_list(length=limit)
        businesses = []
        for k in key_docs:
            biz = await db.businesses.find_one({"_id": k["business_id"]})
            if not biz:
                continue
            businesses.append({
                "business_id": str(biz["_id"]),
                "business_name": biz.get("business_name", ""),
                "email": biz.get("email", ""),
                "calls": k.get("total_calls", 0),
                "revenue": k.get("total_spent", 0),
            })
        return {"businesses": businesses}

    now = datetime.utcnow()
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start = now - timedelta(days=7)
    else:
        start = now - timedelta(days=30)

    pipeline = [
        {"$match": {"business_id": {"$exists": True}, "timestamp": {"$gte": start}}},
        {"$group": {
            "_id": "$business_id",
            "calls": {"$sum": 1},
            "revenue": {"$sum": {"$ifNull": ["$price_per_call", 0]}},
        }},
        {"$sort": {"calls" if metric == "calls" else "revenue": -1}},
        {"$limit": limit},
    ]
    from bson import ObjectId
    businesses = []
    async for row in db.usage_logs.aggregate(pipeline):
        try:
            biz = await db.businesses.find_one({"_id": ObjectId(row["_id"])})
        except Exception:
            biz = None
        if not biz:
            continue
        businesses.append({
            "business_id": str(biz["_id"]),
            "business_name": biz.get("business_name", ""),
            "email": biz.get("email", ""),
            "calls": row["calls"],
            "revenue": row["revenue"],
        })
    return {"businesses": businesses}


# ── Database cleanup (superadmin only) ──────────────────────────────────────

class CleanupRequest(BaseModel):
    target: Literal["expired_leads", "orphaned_logs", "revoked_keys"]
    older_than_days: int = 90
    dry_run: bool = True


@router.post("/maintenance/cleanup")
async def cleanup(data: CleanupRequest, current_user: dict = Depends(require_superadmin)):
    db = get_database()
    cutoff = datetime.utcnow() - timedelta(days=data.older_than_days)

    if data.target == "expired_leads":
        query = {"status": {"$in": ["new", "contacted"]}, "created_at": {"$lt": cutoff}}
        matched = await db.business_leads.count_documents(query)
        deleted = 0
        if not data.dry_run and matched:
            result = await db.business_leads.delete_many(query)
            deleted = result.deleted_count
        return {"dry_run": data.dry_run, "matched": matched, "deleted": deleted}

    if data.target == "orphaned_logs":
        valid_ids = {u["_id"] async for u in db.users.find({}, {"_id": 1})}
        query = {
            "timestamp": {"$lt": cutoff},
            "business_id": {"$exists": False},
            "user_id": {"$nin": list(valid_ids)},
        }
        matched = await db.usage_logs.count_documents(query)
        deleted = 0
        if not data.dry_run and matched:
            result = await db.usage_logs.delete_many(query)
            deleted = result.deleted_count
        return {"dry_run": data.dry_run, "matched": matched, "deleted": deleted}

    # revoked_keys — no revoked_at is tracked anywhere today, so created_at
    # (age of the key slot itself) is the only signal available.
    query = {"is_active": False, "created_at": {"$lt": cutoff}}
    matched_business = await db.business_api_keys.count_documents(query)
    matched_platform = await db.platform_api_keys.count_documents(query)
    matched = matched_business + matched_platform
    deleted = 0
    if not data.dry_run and matched:
        r1 = await db.business_api_keys.delete_many(query)
        r2 = await db.platform_api_keys.delete_many(query)
        deleted = r1.deleted_count + r2.deleted_count
    return {"dry_run": data.dry_run, "matched": matched, "deleted": deleted}
