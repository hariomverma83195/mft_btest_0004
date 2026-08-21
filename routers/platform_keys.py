"""
Platform API Keys — standalone keys for B2B clients (fashion websites, etc.)
NOT tied to any user account. Admin creates them and hands them to website owners.
"""
import secrets
import hashlib
from datetime import datetime
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends, Body
from pydantic import BaseModel
from bson import ObjectId

from routers.admin import require_staff, require_superadmin
from database import get_database

router = APIRouter(prefix="/api/platform-keys", tags=["Platform API Keys"])


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _generate_key() -> str:
    return f"vton_pk_{secrets.token_urlsafe(32)}"


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


# ─── Models ──────────────────────────────────────────────────────────────────

class CreateKeyRequest(BaseModel):
    name: str                        # e.g. "Zara India Website"
    website_url: Optional[str] = ""  # optional reference
    monthly_limit: int = 1000        # max generations per month
    price_per_call: float = 0.0      # optional per-generation billing rate
    notes: Optional[str] = ""


class UpdateKeyRequest(BaseModel):
    name: Optional[str] = None
    monthly_limit: Optional[int] = None
    price_per_call: Optional[float] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None


# ─── Routes ──────────────────────────────────────────────────────────────────

@router.post("")
async def create_platform_key(
    body: CreateKeyRequest,
    current_user: dict = Depends(require_staff),
):
    """Create a new standalone platform API key. Shown ONCE — save it securely."""
    db = get_database()

    raw_key = _generate_key()
    key_hash = _hash_key(raw_key)

    doc = {
        "name": body.name.strip(),
        "website_url": body.website_url or "",
        "notes": body.notes or "",
        "key_hash": key_hash,
        "monthly_limit": body.monthly_limit,
        "price_per_call": body.price_per_call or 0.0,
        "used_this_month": 0,
        "usage_month": datetime.utcnow().strftime("%Y-%m"),
        "total_calls": 0,
        "total_successes": 0,
        "is_active": True,
        "created_at": datetime.utcnow(),
        "last_used": None,
        "created_by": str(current_user.get("_id", current_user.get("username", "admin"))),
    }

    result = await db.platform_api_keys.insert_one(doc)

    return {
        "id": str(result.inserted_id),
        "name": body.name,
        "api_key": raw_key,  # ← shown ONCE
        "monthly_limit": body.monthly_limit,
        "warning": "⚠️  Save this key now. It will NOT be shown again.",
    }


@router.get("")
async def list_platform_keys(current_user: dict = Depends(require_staff)):
    """List all platform API keys (key values NOT exposed — only metadata)."""
    db = get_database()
    docs = await db.platform_api_keys.find({}).sort("created_at", -1).to_list(length=500)
    for d in docs:
        d["id"] = str(d.pop("_id"))
        d.pop("key_hash", None)  # never expose hash
    return {"total": len(docs), "keys": docs}


@router.put("/{key_id}")
async def update_platform_key(
    key_id: str,
    body: UpdateKeyRequest,
    current_user: dict = Depends(require_staff),
):
    """Update name, monthly limit, notes, or active status."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    updates = {k: v for k, v in body.dict().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="Nothing to update")

    result = await db.platform_api_keys.update_one({"_id": oid}, {"$set": updates})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Key not found")

    return {"message": "Updated successfully"}


@router.post("/{key_id}/revoke")
async def revoke_platform_key(key_id: str, current_user: dict = Depends(require_staff)):
    """Deactivate a key — it will immediately stop working."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    await db.platform_api_keys.update_one({"_id": oid}, {"$set": {"is_active": False}})
    return {"message": "Key revoked"}


@router.post("/{key_id}/activate")
async def activate_platform_key(key_id: str, current_user: dict = Depends(require_staff)):
    """Reactivate a previously revoked key."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    await db.platform_api_keys.update_one({"_id": oid}, {"$set": {"is_active": True}})
    return {"message": "Key activated"}


@router.post("/{key_id}/regenerate")
async def regenerate_platform_key(key_id: str, current_user: dict = Depends(require_superadmin)):
    """Generate a new secret value for an existing key slot (old value immediately invalid)."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    raw_key = _generate_key()
    key_hash = _hash_key(raw_key)

    result = await db.platform_api_keys.update_one(
        {"_id": oid},
        {"$set": {"key_hash": key_hash, "is_active": True}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Key not found")

    return {
        "api_key": raw_key,
        "warning": "⚠️  Save this key now. It will NOT be shown again.",
    }


@router.delete("/{key_id}")
async def delete_platform_key(key_id: str, current_user: dict = Depends(require_superadmin)):
    """Permanently delete a platform key entry."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    await db.platform_api_keys.delete_one({"_id": oid})
    return {"message": "Key deleted permanently"}


@router.get("/{key_id}/usage")
async def get_key_usage(key_id: str, current_user: dict = Depends(require_staff)):
    """Get detailed usage statistics for a platform key."""
    db = get_database()
    try:
        oid = ObjectId(key_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid key ID")

    key = await db.platform_api_keys.find_one({"_id": oid})
    if not key:
        raise HTTPException(status_code=404, detail="Key not found")

    # Last 20 usage logs
    logs = await db.platform_usage_logs.find(
        {"key_id": key_id}
    ).sort("timestamp", -1).limit(20).to_list(length=20)

    for l in logs:
        l.pop("_id", None)

    price_per_call = key.get("price_per_call", 0) or 0
    total_calls = key.get("total_calls", 0)
    used_this_month = key.get("used_this_month", 0)

    # Per-customer usage, aggregated from usage_logs the same way
    # routers/businesses.py's dashboard does for business keys.
    customer_pipeline = [
        {"$match": {"platform_key_id": key_id}},
        {"$group": {
            "_id": "$customer_id",
            "calls": {"$sum": 1},
            "last_used": {"$max": "$timestamp"},
        }},
        {"$sort": {"calls": -1}},
        {"$limit": 50},
    ]
    customer_usage = []
    async for row in db.usage_logs.aggregate(customer_pipeline):
        customer_usage.append({
            "customer_id": row["_id"] or "unknown",
            "customer_email": None,
            "customer_name": None,
            "calls": row["calls"],
            "successes": row["calls"],
            "last_used": row["last_used"].isoformat() if row.get("last_used") else None,
        })

    return {
        "id": key_id,
        "name": key.get("name"),
        "total_calls": total_calls,
        "total_successes": key.get("total_successes", 0),
        "used_this_month": used_this_month,
        "monthly_limit": key.get("monthly_limit", 0),
        "price_per_call": price_per_call,
        "spent_this_month": used_this_month * price_per_call,
        "total_spent": total_calls * price_per_call,
        "last_used": key.get("last_used"),
        "customer_usage": customer_usage,
        "recent_logs": logs,
    }


# ─── Internal helper (used by auth) ──────────────────────────────────────────

async def validate_platform_key(raw_key: str) -> Optional[dict]:
    """
    Validate a raw platform API key. Returns the key document or None.
    Automatically resets monthly counter when the month rolls over.
    """
    db = get_database()
    key_hash = _hash_key(raw_key)
    doc = await db.platform_api_keys.find_one({"key_hash": key_hash})

    if not doc:
        return None
    if not doc.get("is_active", False):
        return None

    # Monthly reset
    current_month = datetime.utcnow().strftime("%Y-%m")
    if doc.get("usage_month") != current_month:
        await db.platform_api_keys.update_one(
            {"_id": doc["_id"]},
            {"$set": {"used_this_month": 0, "usage_month": current_month}},
        )
        doc["used_this_month"] = 0
        doc["usage_month"] = current_month

    # Quota check
    if doc.get("used_this_month", 0) >= doc.get("monthly_limit", 0):
        return None  # quota exceeded → treat as invalid (caller will 429)

    return doc


async def record_platform_key_usage(key_id: str, success: bool = True):
    """Increment usage counters and update last_used timestamp."""
    db = get_database()
    current_month = datetime.utcnow().strftime("%Y-%m")

    try:
        oid = ObjectId(key_id)
    except Exception:
        return

    inc = {"total_calls": 1, "used_this_month": 1}
    if success:
        inc["total_successes"] = 1

    await db.platform_api_keys.update_one(
        {"_id": oid},
        {"$inc": inc, "$set": {"last_used": datetime.utcnow(), "usage_month": current_month}},
    )

    await db.platform_usage_logs.insert_one({
        "key_id": str(key_id),
        "timestamp": datetime.utcnow(),
        "success": success,
    })
