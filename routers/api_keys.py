"""
API Key Management Router
Endpoints for generating, revoking, and managing user API keys
"""
from fastapi import APIRouter, HTTPException, Depends, Body
from typing import Optional
from datetime import datetime
from bson import ObjectId

from auth import get_current_user
from database import get_database
from api_key_manager import generate_api_key, hash_api_key
# TEAM_001: Bug fix — require_superadmin was duplicated here; import from admin instead
from routers.admin import require_staff, require_superadmin

router = APIRouter(prefix="/api/keys", tags=["API Keys"])


@router.post("/generate/{user_id}")
async def generate_user_api_key(
    user_id: str,
    settings: dict = Body(...),
    current_user: dict = Depends(require_staff)
):
    """
    Generate a new API key for a user
    Only staff can generate keys
    
    Body:
    {
        "cost_per_generation": 0.10,
        "initial_balance": 100.00
    }
    """
    db = get_database()
    
    # Find user
    try:
        user_obj_id = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    user = await db.users.find_one({"_id": user_obj_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Generate new API key
    api_key = generate_api_key()
    api_key_hash = hash_api_key(api_key)
    
    # Get settings
    cost_per_generation = settings.get("cost_per_generation", 0.10)
    initial_balance = settings.get("initial_balance", 0)
    
    # Update user with API key
    await db.users.update_one(
        {"_id": user_obj_id},
        {
            "$set": {
                "api_key": api_key,  # Store actual key for superadmin viewing
                "api_key_hash": api_key_hash,
                "api_key_active": True,
                "api_cost_per_generation": cost_per_generation,
                "api_balance": initial_balance,
                "api_key_created_at": datetime.utcnow(),
                "api_key_last_used": None
            }
        }
    )
    
    return {
        "message": "API key generated successfully",
        "api_key": api_key,  # Show once, won't be retrievable again
        "cost_per_generation": cost_per_generation,
        "initial_balance": initial_balance,
        "warning": "Save this key securely. It won't be shown again."
    }


@router.put("/settings/{user_id}")
async def update_api_key_settings(
    user_id: str,
    settings: dict = Body(...),
    current_user: dict = Depends(require_staff)
):
    """
    Update API key settings for a user
    
    Body:
    {
        "cost_per_generation": 0.15,
        "add_balance": 50.00  # Optional, add to existing balance
    }
    """
    db = get_database()
    
    try:
        user_obj_id = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    update_fields = {}
    
    if "cost_per_generation" in settings:
        update_fields["api_cost_per_generation"] = settings["cost_per_generation"]
    
    if "add_balance" in settings and settings["add_balance"] > 0:
        # Use $inc to add to balance
        await db.users.update_one(
            {"_id": user_obj_id},
            {"$inc": {"api_balance": settings["add_balance"]}}
        )
    
    if update_fields:
        await db.users.update_one(
            {"_id": user_obj_id},
            {"$set": update_fields}
        )
    
    return {"message": "API key settings updated successfully"}


@router.post("/revoke/{user_id}")
async def revoke_api_key(
    user_id: str,
    current_user: dict = Depends(require_staff)
):
    """
    Revoke (deactivate) a user's API key
    """
    db = get_database()
    
    try:
        user_obj_id = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    await db.users.update_one(
        {"_id": user_obj_id},
        {"$set": {"api_key_active": False}}
    )
    
    return {"message": "API key revoked successfully"}


@router.post("/reactivate/{user_id}")
async def reactivate_api_key(
    user_id: str,
    current_user: dict = Depends(require_staff)
):
    """
    Reactivate a previously revoked API key
    """
    db = get_database()
    
    try:
        user_obj_id = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    user = await db.users.find_one({"_id": user_obj_id})
    
    if not user or not user.get("api_key_hash"):
        raise HTTPException(
            status_code=400,
            detail="No API key exists for this user. Generate a new one."
        )
    
    await db.users.update_one(
        {"_id": user_obj_id},
        {"$set": {"api_key_active": True}}
    )
    
    return {"message": "API key reactivated successfully"}


@router.get("/stats/{user_id}")
async def get_user_api_stats(
    user_id: str,
    current_user: dict = Depends(require_staff)
):
    """
    Get API usage statistics for a specific user
    """
    db = get_database()
    
    # Get user info
    try:
        user_obj_id = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    user = await db.users.find_one({"_id": user_obj_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Get usage logs
    logs = await db.api_usage_logs.find({"user_id": user_id}).sort("timestamp", -1).limit(100).to_list(length=100)
    
    # Calculate totals
    total_calls = len(logs)
    total_cost = sum(log.get("cost", 0) for log in logs)
    successful_calls = sum(1 for log in logs if log.get("status") == "success")
    failed_calls = total_calls - successful_calls
    
    return {
        "user_id": user_id,
        "username": user.get("username"),
        "api_key_active": user.get("api_key_active", False),
        "current_balance": user.get("api_balance", 0),
        "cost_per_generation": user.get("api_cost_per_generation", 0),
        "total_api_calls": total_calls,
        "successful_calls": successful_calls,
        "failed_calls": failed_calls,
        "total_cost": round(total_cost, 2),
        "average_cost_per_call": round(total_cost / total_calls, 2) if total_calls > 0 else 0,
        "last_used": user.get("api_key_last_used"),
        "created_at": user.get("api_key_created_at")
    }


@router.get("/analytics/all")
async def get_all_users_analytics(
    current_user: dict = Depends(require_staff)
):
    """
    Get API usage analytics for all users with API keys
    """
    db = get_database()
    
    # Find all users with API keys
    users_with_keys = await db.users.find({
        "api_key_hash": {"$exists": True}
    }).to_list(length=1000)
    
    analytics = []
    
    for user in users_with_keys:
        user_id = str(user["_id"])
        
        # Get usage count
        usage_count = await db.api_usage_logs.count_documents({"user_id": user_id})
        
        # Get total cost
        pipeline = [
            {"$match": {"user_id": user_id}},
            {"$group": {"_id": None, "total_cost": {"$sum": "$cost"}}}
        ]
        cost_result = await db.api_usage_logs.aggregate(pipeline).to_list(length=1)
        total_cost = cost_result[0]["total_cost"] if cost_result else 0
        
        analytics.append({
            "user_id": user_id,
            "username": user.get("username"),
            "email": user.get("email"),
            "api_key_active": user.get("api_key_active", False),
            "balance": user.get("api_balance", 0),
            "cost_per_generation": user.get("api_cost_per_generation", 0),
            "total_calls": usage_count,
            "total_spent": round(total_cost, 2),
            "last_used": user.get("api_key_last_used"),
            "created_at": user.get("api_key_created_at")
        })
    
    # Sort by total calls (most active first)
    analytics.sort(key=lambda x: x["total_calls"], reverse=True)
    
    return {
        "total_users_with_keys": len(analytics),
        "users": analytics
    }




@router.get("/list/all")
async def list_all_api_keys(
    current_user: dict = Depends(require_superadmin)
):
    """
    List all users with API keys (Superadmin only)
    Shows detailed information for API Keys Management table
    """
    db = get_database()
    
    # Find all users with API keys
    users_with_keys = await db.users.find({
        "api_key_hash": {"$exists": True}
    }).to_list(length=1000)
    
    result = []
    
    for user in users_with_keys:
        user_id = str(user["_id"])
        
        # Get usage stats
        usage_count = await db.api_usage_logs.count_documents({"user_id": user_id})
        
        # Get total cost
        pipeline = [
            {"$match": {"user_id": user_id}},
            {"$group": {"_id": None, "total_cost": {"$sum": "$cost"}}}
        ]
        cost_result = await db.api_usage_logs.aggregate(pipeline).to_list(length=1)
        total_cost = cost_result[0]["total_cost"] if cost_result else 0
        
        result.append({
            "user_id": user_id,
            "username": user.get("username"),
            "email": user.get("email"),
            "api_key": user.get("api_key", "N/A"),  # Actual key for superadmin
            "api_key_hash": user.get("api_key_hash"),  # Hash for reference
            "api_key_active": user.get("api_key_active", False),
            "balance": user.get("api_balance", 0),
            "cost_per_generation": user.get("api_cost_per_generation", 0),
            "total_calls": usage_count,
            "total_spent": round(total_cost, 2),
            "last_used": user.get("api_key_last_used"),
            "created_at": user.get("api_key_created_at")
        })
    
    # Sort by created date (newest first)
    result.sort(key=lambda x: x.get("created_at") or datetime.min, reverse=True)
    
    return {
        "total": len(result),
        "api_keys": result
    }
