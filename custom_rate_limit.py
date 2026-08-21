"""
Custom Anti-Abuse Rate Limiting
Uses database fields for quota tracking - easily updateable!

TEAM_001: PLAN_LIMITS is the single source of truth for daily quotas.
          rate_limit.py imports from here to stay in sync.
"""
from datetime import datetime, timedelta
from typing import Tuple
from fastapi import HTTPException

# TEAM_001: Canonical daily quota limits per plan (per-user, resets midnight UTC)
PLAN_LIMITS = {
    'free': 50,           # 50 generations per day
    'pro': 500,           # 500 generations per day
    'enterprise': 10000   # effectively unlimited
}
IP_LIMIT = 200  # Per unique IP, regardless of how many accounts share it



async def check_and_increment_quota(
    db,
    user_id,
    username: str,
    ip_address: str,
    plan: str = "free"
) -> Tuple[int, int]:
    """
    Check both user and IP quotas, increment if allowed.
    
    Returns: (user_quota_used, ip_quota_used)
    Raises: HTTPException if limit exceeded
    """
    today = datetime.utcnow().date()
    today_str = today.isoformat()
    
    # ===== CHECK USER QUOTA =====
    user = await db.users.find_one({"_id": user_id})

    # Admin user (hardcoded, not in DB) — skip quota checks
    if user is None:
        return 0, 0

    # Get limits — an admin-set per-user override takes precedence over the plan default
    user_limit = user.get("daily_limit") or PLAN_LIMITS.get(plan, PLAN_LIMITS['free'])

    # Reset if new day
    last_reset = user.get('quota_reset_date')
    if last_reset != today_str:
        # New day - reset quota
        await db.users.update_one(
            {"_id": user_id},
            {"$set": {
                "quota_used_today": 0,
                "quota_reset_date": today_str
            }}
        )
        user_quota = 0
    else:
        user_quota = user.get('quota_used_today', 0)
    
    # Check if user limit exceeded
    if user_quota >= user_limit:
        raise HTTPException(
            status_code=429,
            detail=f"User quota exceeded! Plan: {plan}, Used: {user_quota}/{user_limit}. "
                   f"Upgrade plan or reset 'quota_used_today' in database to 0."
        )
    
    # ===== CHECK IP QUOTA =====
    ip_doc = await db.ip_quotas.find_one({"ip_address": ip_address})
    
    if ip_doc:
        # Reset if new day
        if ip_doc.get('quota_reset_date') != today_str:
            await db.ip_quotas.update_one(
                {"ip_address": ip_address},
                {"$set": {
                    "quota_used_today": 0,
                    "quota_reset_date": today_str
                }}
            )
            ip_quota = 0
        else:
            ip_quota = ip_doc.get('quota_used_today', 0)
    else:
        # Create new IP document
        await db.ip_quotas.insert_one({
            "ip_address": ip_address,
            "quota_used_today": 0,
            "quota_reset_date": today_str,
            "first_seen": datetime.utcnow()
        })
        ip_quota = 0
    
    # Check if IP limit exceeded (anti-abuse)
    if ip_quota >= IP_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"IP quota exceeded: {ip_quota}/{IP_LIMIT}. "
                   f"Creating multiple accounts won't bypass this! "
                   f"Reset 'quota_used_today' for IP {ip_address} in database."
        )
    
    # ===== BOTH CHECKS PASSED - INCREMENT =====
    # Increment user quota
    await db.users.update_one(
        {"_id": user_id},
        {"$inc": {"quota_used_today": 1}}
    )
    
    # Increment IP quota
    await db.ip_quotas.update_one(
        {"ip_address": ip_address},
        {"$inc": {"quota_used_today": 1}}
    )
    
    return user_quota + 1, ip_quota + 1


async def get_quota_status(db, user_id, ip_address: str, plan: str = "free"):
    """
    Get current quota status without incrementing.
    Used for profile page display.
    """
    today = datetime.utcnow().date().isoformat()

    # Get user quota
    user = await db.users.find_one({"_id": user_id})
    user_limit = (user.get("daily_limit") if user else None) or PLAN_LIMITS.get(plan, PLAN_LIMITS['free'])
    if not user or user.get('quota_reset_date') != today:
        user_quota = 0
    else:
        user_quota = user.get('quota_used_today', 0)
    
    # Get IP quota
    ip_doc = await db.ip_quotas.find_one({"ip_address": ip_address})
    if ip_doc and ip_doc.get('quota_reset_date') == today:
        ip_quota = ip_doc.get('quota_used_today', 0)
    else:
        ip_quota = 0
    
    return {
        "user_quota_used": user_quota,
        "user_quota_limit": user_limit,
        "user_quota_remaining": max(0, user_limit - user_quota),
        "ip_quota_used": ip_quota,
        "ip_quota_limit": IP_LIMIT,
        "ip_quota_remaining": max(0, IP_LIMIT - ip_quota)
    }
