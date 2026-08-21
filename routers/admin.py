"""
Admin Router - Protected admin endpoints
"""
from fastapi import APIRouter, HTTPException, status, Depends, Query, Body
from typing import List, Optional
from datetime import datetime, timedelta

from auth import get_current_user
from database import get_database
from bson import ObjectId

router = APIRouter(prefix="/api/admin", tags=["Admin"])


# Admin authorization dependency
async def require_staff(current_user: dict = Depends(get_current_user)):
    """
    Verify user has staff access (superadmin, admin, or manager)
    """
    allowed_roles = ['superadmin', 'admin', 'manager']
    if current_user.get('role') not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Staff access required"
        )
    return current_user

# Specific Superadmin dependency
async def require_superadmin(current_user: dict = Depends(require_staff)):
    if current_user.get('role') != 'superadmin':
        raise HTTPException(
            status_code=403,
            detail="Superadmin privileges required"
        )
    return current_user


# TEAM_003: Dedicated admin login — accepts {email, password} from the admin panel.
# Hardcoded admin credentials; no OTP flow.
import os
from pydantic import BaseModel as PydanticBaseModel

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "mohak@gmail.com")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")


class AdminLoginRequest(PydanticBaseModel):
    email: str
    password: str


@router.post("/login")
async def admin_login(data: AdminLoginRequest):
    """
    Admin login with hardcoded email + password. Returns JWT tokens directly.
    """
    if data.email.lower() != ADMIN_EMAIL.lower() or data.password != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    from auth import create_access_token, create_refresh_token

    access_token = create_access_token(
        data={"sub": ADMIN_EMAIL, "user_id": "admin_id", "role": "superadmin"}
    )
    refresh_token = create_refresh_token(
        data={"sub": ADMIN_EMAIL, "user_id": "admin_id", "role": "superadmin"}
    )

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "username": ADMIN_EMAIL,
        "role": "superadmin"
    }


@router.get("/stats")
async def get_admin_stats(current_user: dict = Depends(require_staff)):
    """
    Get dashboard statistics
    """
    db = get_database()
    
    # Managers only see Client stats
    is_manager = current_user.get('role') == 'manager'
    
    # User statistics - count clients (and legacy users)
    if is_manager:
        query = {
            "$or": [
                {"role": "client"},
                {"role": {"$exists": False}},
                {"role": None},
                {"role": "user"}  # Legacy
            ]
        }
    else:
        query = {}
    
    total_users = await db.users.count_documents(query)
    active_users = await db.users.count_documents({**query, "is_active": True})
    inactive_users = total_users - active_users
    
    # Plan distribution (Only for clients)
    free_users = await db.users.count_documents({"plan": "free", **query})
    pro_users = await db.users.count_documents({"plan": "pro", **query})
    enterprise_users = await db.users.count_documents({"plan": "enterprise", **query})
    
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=7)
    month_start = today_start - timedelta(days=30)

    today_requests = await db.usage_logs.count_documents({
        "timestamp": {"$gte": today_start}
    })
    # TEAM_001: Bug fix — were hardcoded to 0; now use real date-range queries
    week_requests = await db.usage_logs.count_documents({
        "timestamp": {"$gte": week_start}
    })
    month_requests = await db.usage_logs.count_documents({
        "timestamp": {"$gte": month_start}
    })
    all_time_requests = await db.usage_logs.count_documents({})

    # Response
    return {
        "total_users": total_users,
        "total_usage_today": today_requests,
        "total_usage_week": week_requests,
        "total_usage_month": month_requests,
        "total_usage_all_time": all_time_requests,
        "users": {
            "total": total_users,
            "active": active_users,
            "inactive": inactive_users
        },
        "plans": {
            "free": free_users,
            "pro": pro_users,
            "enterprise": enterprise_users
        },
        "requests": {
            "today": today_requests,
            "week": week_requests,
            "month": month_requests
        },
        "viewer_role": current_user.get('role')
    }


@router.get("/users")
async def list_users(
    current_user: dict = Depends(require_staff),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=1000),
    search: Optional[str] = None,
    plan_filter: Optional[str] = None,
    role_filter: Optional[str] = None
):
    """
    List users with pagination and filters
    """
    db = get_database()
    
    # Managers can ONLY see non-staff users (exclude superadmin, admin, manager)
    if current_user.get('role') == 'manager':
        # Don't allow filtering - force exclusion of staff roles
        role_filter = None
        
    # Build query
    query = {}
    
    # Role filter logic
    if role_filter:
        if role_filter == 'staff':
            query["role"] = {"$in": ["superadmin", "admin", "manager"]}
        else:
            query["role"] = role_filter
    elif current_user.get('role') == 'manager':
        # Managers see everyone EXCEPT staff roles (including users with missing role field)
        query["$or"] = [
            {"role": {"$nin": ["superadmin", "admin", "manager"]}},
            {"role": {"$exists": False}},
            {"role": None}
        ]

    if search:
        query["$or"] = [
            {"username": {"$regex": search, "$options": "i"}},
            {"email": {"$regex": search, "$options": "i"}}
        ]
        
    if plan_filter and plan_filter != "all":
        query["plan"] = plan_filter
    
    # Get users
    users_cursor = db.users.find(query).skip(skip).limit(limit).sort("created_at", -1)
    users = await users_cursor.to_list(length=limit)
    
    # Get total count
    total = await db.users.count_documents(query)
    
    # Format response
    user_list = []
    for user in users:
        user_list.append({
            "_id": str(user["_id"]),
            "username": user.get("username"),
            "email": user.get("email"),
            "plan": user.get("plan", "free"),
            "quota_used": user.get("quota_used_today", 0),
            "is_active": user.get("is_active", True),
            "created_at": user.get("created_at"),
            "role": user.get("role", "user"),
            "api_key_active": user.get("api_key_active", False),
            "daily_limit": user.get("daily_limit")
        })
    
    return {
        "users": user_list,
        "total": total,
        "skip": skip,
        "limit": limit
    }


@router.get("/users/{user_id}")
async def get_user_details(
    user_id: str,
    current_user: dict = Depends(require_staff)
):
    """
    Get detailed information about a specific user
    """
    db = get_database()
    
    try:
        user = await db.users.find_one({"_id": ObjectId(user_id)})
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
        
    # ACCESS CONTROL: Managers cannot view Staff
    if current_user.get('role') == 'manager':
        if user.get('role') in ['superadmin', 'admin', 'manager']:
             raise HTTPException(status_code=403, detail="Access denied: Cannot view staff profiles")
    
    # Get usage stats
    total_requests = await db.usage_logs.count_documents({"user_id": user["_id"]})
    
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today_requests = await db.usage_logs.count_documents({
        "user_id": user["_id"],
        "timestamp": {"$gte": today_start}
    })
    
    # Get recent logs
    recent_logs_cursor = db.usage_logs.find({
        "user_id": user["_id"]
    }).sort("timestamp", -1).limit(10)
    recent_logs = await recent_logs_cursor.to_list(length=10)
    
    return {
        "_id": str(user["_id"]),
        "username": user.get("username"),
        "email": user.get("email"),
        "plan": user.get("plan", "free"),
        "role": user.get("role", "user"),
        "quota_used_today": user.get("quota_used_today", 0),
        "quota_reset_date": user.get("quota_reset_date"),
        "is_active": user.get("is_active", True),
        "created_at": user.get("created_at"),
        "daily_limit": user.get("daily_limit"),
        "api_key_requested": user.get("api_key_requested", False),
        "plan_history": user.get("plan_history", []),
        "total_requests": total_requests,
        "today_requests": today_requests,
        "recent_activity": [
            {
                "timestamp": log.get("timestamp"),
                "endpoint": log.get("endpoint"),
                "category": log.get("category")
            }
            for log in recent_logs
        ]
    }


@router.put("/users/{user_id}/update")
async def update_user_data(
    user_id: str,
    update_data: dict = Body(...),
    current_user: dict = Depends(require_staff)
):
    """
    Update user details with RBAC
    """
    db = get_database()
    
    try:
        oid = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
        
    # Fetch target user first to check permissions
    target_user = await db.users.find_one({"_id": oid})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
        
    # RBAC Checks
    updater_role = current_user.get('role')
    target_role = target_user.get('role', 'user')
    
    # Managers cannot edit Staff
    if updater_role == 'manager':
        if target_role in ['superadmin', 'admin', 'manager']:
            raise HTTPException(status_code=403, detail="Managers cannot edit staff accounts")
        
        # Managers cannot promote users to staff
        if "role" in update_data and update_data["role"] != 'user':
             raise HTTPException(status_code=403, detail="Managers cannot promote users to staff")

    # Build update
    update_fields = {}
    push_fields = {}

    if "plan" in update_data:
        # Validate plan
        if update_data["plan"] not in ["free", "pro", "enterprise"]:
             raise HTTPException(status_code=400, detail="Invalid plan")
        update_fields["plan"] = update_data["plan"]

        old_plan = target_user.get("plan", "free")
        if update_data["plan"] != old_plan:
            push_fields["plan_history"] = {
                "from_plan": old_plan,
                "to_plan": update_data["plan"],
                "changed_at": datetime.utcnow(),
                "changed_by": current_user.get("username", "admin"),
            }

    if "quota_used_today" in update_data:
        update_fields["quota_used_today"] = update_data["quota_used_today"]

    if "daily_limit" in update_data:
        # Allow clearing the override by passing null
        update_fields["daily_limit"] = update_data["daily_limit"]

    if "is_active" in update_data:
        update_fields["is_active"] = update_data["is_active"]

    # Role updates (Only superadmin/admin can change roles)
    if "role" in update_data and updater_role in ['superadmin', 'admin']:
        # Prevent self-demotion lockout if needed, but let's allow flexibility
        update_fields["role"] = update_data["role"]

    if not update_fields:
        return {"message": "No fields to update"}

    # Update user
    update_op = {"$set": update_fields}
    if push_fields:
        update_op["$push"] = push_fields

    await db.users.update_one(
        {"_id": oid},
        update_op
    )

    return {
        "success": True,
        "message": "User updated successfully",
        "updated_fields": update_fields
    }


@router.post("/users/{user_id}/reset-quota")
async def reset_user_quota(
    user_id: str,
    current_user: dict = Depends(require_staff)
):
    db = get_database()
    try:
        oid = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
        
    # Check permissions logic
    target_user = await db.users.find_one({"_id": oid})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
        
    if current_user.get('role') == 'manager':
        if target_user.get('role') in ['superadmin', 'admin', 'manager']:
            raise HTTPException(status_code=403, detail="Access denied")

    await db.users.update_one(
        {"_id": oid},
        {"$set": {"quota_used_today": 0}}
    )
    
    return {"success": True, "message": "Quota reset"}


@router.post("/users")
async def create_user(
    user_data: dict = Body(...),
    current_user: dict = Depends(require_staff)
):
    """
    Create a new user (Staff or Client)
    """
    from auth import get_password_hash
    
    # Permission Check
    creator_role = current_user.get('role')
    new_user_role = user_data.get("role", "user")
    
    # Managers can only create 'user' role clients
    if creator_role == 'manager':
        if new_user_role != 'user':
            raise HTTPException(status_code=403, detail="Managers can only create Clients")
            
    # Regular Admins cannot create Superadmins (Optional rule)
    
    db = get_database()
    
    username = user_data.get("username")
    email = user_data.get("email")
    password = user_data.get("password")
    
    if not all([username, email, password]):
         raise HTTPException(status_code=400, detail="Missing required fields")

    # Check existence
    if await db.users.find_one({"username": username}) or await db.users.find_one({"email": email}):
        raise HTTPException(status_code=400, detail="User already exists")
        
    # Create
    new_user = {
        "username": username,
        "email": email,
        "hashed_password": get_password_hash(password),
        "role": new_user_role,
        "plan": user_data.get("plan", "free"),
        "quota_used_today": 0,
        "quota_reset_date": datetime.utcnow().date().isoformat(),
        "created_at": datetime.utcnow(),
        "is_active": True
    }
    
    result = await db.users.insert_one(new_user)
    
    return {
        "success": True,
        "user_id": str(result.inserted_id)
    }


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: str,
    current_user: dict = Depends(require_superadmin)
):
    """
    Delete a user (Superadmin only). Also removes their API keys and usage logs.
    """
    db = get_database()
    
    try:
        oid = ObjectId(user_id)
    except:
        raise HTTPException(status_code=400, detail="Invalid user ID")
    
    target_user = await db.users.find_one({"_id": oid})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Cannot delete superadmins
    if target_user.get("role") == "superadmin":
        raise HTTPException(status_code=403, detail="Cannot delete superadmin accounts")
    
    # Delete user
    await db.users.delete_one({"_id": oid})
    
    # Clean up related data
    await db.api_keys.delete_many({"user_id": str(oid)})
    await db.usage_logs.delete_many({"user_id": oid})
    
    return {"success": True, "message": f"User {target_user.get('username', user_id)} deleted"}
@router.post("/ip/{ip_address}/reset-quota")
async def reset_ip_quota(
    ip_address: str,
    current_user: dict = Depends(require_staff)
):
    # Allow managers to reset IP quotas? Yes, that's client related.
    db = get_database()
    await db.ip_quotas.update_one(
        {"ip_address": ip_address},
        {"$set": {"quota_used_today": 0}}
    )
    return {"success": True}


@router.get("/logs")
async def get_usage_logs(
    current_user: dict = Depends(require_staff),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    username: Optional[str] = None
):
    # Managers technically can see all logs? 
    # Or should we filter logs only for 'user' role users?
    # For performance, we'll allow seeing logs for now, or just filter by username if provided.
    
    db = get_database()
    query = {}
    if username:
        query["username"] = username
        
    logs = await db.usage_logs.find(query).sort("timestamp", -1).skip(skip).limit(limit).to_list(length=limit)
    total = await db.usage_logs.count_documents(query)
    
    return {
        "logs": logs,
        "total": total
    }

@router.get("/roles")
async def list_roles(current_user: dict = Depends(require_staff)):
    """
    List available roles
    """
    db = get_database()
    
    # Static system roles - Only 2 core roles
    system_roles = [
        {"name": "superadmin", "description": "Full system access", "type": "system"},
        {"name": "manager", "description": "Can manage clients only", "type": "system"}
    ]
    
    # Custom roles
    custom_roles = await db.roles.find().to_list(length=100)
    
    return {
        "system_roles": system_roles,
        "custom_roles": [{**r, "_id": str(r["_id"])} for r in custom_roles]
    }

@router.post("/roles")
async def create_role(
    role_data: dict = Body(...),
    current_user: dict = Depends(require_superadmin)
):
    """
    Create a new custom role
    """
    db = get_database()
    
    name = role_data.get("name")
    description = role_data.get("description", "")
    permissions = role_data.get("permissions", []) # access_staff, manage_roles, etc.
    
    if not name:
        raise HTTPException(status_code=400, detail="Role name required")
        
    name = name.lower()
    if name in ["superadmin", "admin", "manager", "user"]:
        raise HTTPException(status_code=400, detail="Cannot duplicate system role names")
        
    if await db.roles.find_one({"name": name}):
        raise HTTPException(status_code=400, detail="Role already exists")
        
    new_role = {
        "name": name,
        "description": description,
        "permissions": permissions, 
        "created_by": current_user.get("username"),
        "created_at": datetime.utcnow()
    }
    
    result = await db.roles.insert_one(new_role)
    
    return {"success": True, "role_id": str(result.inserted_id), "name": name}

@router.delete("/roles/{role_name}")
async def delete_role(
    role_name: str,
    current_user: dict = Depends(require_superadmin)
):
    db = get_database()
    
    if role_name in ["superadmin", "admin", "manager", "user"]:
        raise HTTPException(status_code=400, detail="Cannot delete system roles")
        
    if await db.users.find_one({"role": role_name}):
        raise HTTPException(status_code=400, detail="Cannot delete: Users still assigned this role")
        
    result = await db.roles.delete_one({"name": role_name})
    
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Role not found")
        
    return {"success": True, "message": f"Role {role_name} deleted"}
