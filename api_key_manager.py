"""
API Key Management System
Handles generation, validation, and tracking of API keys
"""
import secrets
import hashlib
from datetime import datetime
from typing import Optional
from fastapi import HTTPException, Depends, Header
from bson import ObjectId  # TEAM_001: needed for correct _id queries
from database import get_database


def generate_api_key() -> str:
    """
    Generate a secure API key
    Format: vton_sk_<random_32_chars>
    """
    random_part = secrets.token_urlsafe(32)
    return f"vton_sk_{random_part}"


def hash_api_key(api_key: str) -> str:
    """
    Hash API key for secure storage
    Only store hashed version in database
    """
    return hashlib.sha256(api_key.encode()).hexdigest()


async def get_user_by_api_key(api_key: str) -> Optional[dict]:
    """
    Verify API key and return user
    """
    db = get_database()
    
    # Hash the provided key
    hashed_key = hash_api_key(api_key)
    
    # Find user with this key
    user = await db.users.find_one({"api_key_hash": hashed_key})
    
    if not user:
        return None
    
    # Check if API key is active
    if not user.get("api_key_active", False):
        return None
    
    return user


async def validate_api_key(x_api_key: str = Header(None)) -> dict:
    """
    Dependency to validate API key from header
    Usage: current_user = Depends(validate_api_key)
    """
    if not x_api_key:
        raise HTTPException(
            status_code=401,
            detail="API key required. Provide X-API-Key header."
        )
    
    user = await get_user_by_api_key(x_api_key)
    
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid or inactive API key"
        )
    
    return user


async def log_api_usage(
    user_id: str,
    endpoint: str,
    cost: float,
    status: str = "success",
    metadata: dict = None
):
    """
    Log API usage to database
    """
    db = get_database()
    
    log_entry = {
        "user_id": user_id,
        "endpoint": endpoint,
        "cost": cost,
        "status": status,
        "timestamp": datetime.utcnow(),
        "metadata": metadata or {}
    }
    
    await db.api_usage_logs.insert_one(log_entry)


async def check_user_balance(user_id, cost: float) -> bool:
    """
    Check if user has enough balance for the operation.
    Returns True if balance sufficient, False otherwise.
    """
    db = get_database()

    # TEAM_001: Bug fix — _id must be ObjectId, not raw str
    try:
        oid = ObjectId(user_id) if not isinstance(user_id, ObjectId) else user_id
    except Exception:
        return False

    user = await db.users.find_one({"_id": oid})

    if not user:
        return False

    current_balance = user.get("api_balance", 0)
    return current_balance >= cost


async def deduct_balance(user_id, cost: float):
    """
    Deduct cost from user's API balance.
    """
    db = get_database()

    # TEAM_001: Bug fix — _id must be ObjectId, not raw str
    try:
        oid = ObjectId(user_id) if not isinstance(user_id, ObjectId) else user_id
    except Exception:
        return

    await db.users.update_one(
        {"_id": oid},
        {"$inc": {"api_balance": -cost}}
    )
