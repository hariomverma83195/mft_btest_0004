"""
Authentication router with signup, login, and user management endpoints
"""
from fastapi import APIRouter, HTTPException, status, Depends, Request
from datetime import datetime
from bson import ObjectId

from models.user import UserCreate, UserLogin, UserResponse, Token
from database import get_database
from auth import (
    get_password_hash,
    verify_password,
    create_access_token,
    create_refresh_token,
    get_current_user,
    verify_refresh_token
)

from fastapi import APIRouter, HTTPException, status, Depends, Request, BackgroundTasks

router = APIRouter(
    prefix="/api/auth",
    tags=["Authentication"]
)

@router.post("/signup", response_model=dict, status_code=status.HTTP_201_CREATED)
async def signup(user: UserCreate, background_tasks: BackgroundTasks):
    """
    Register a new user and send OTP via email (background task).
    """
    db = get_database()
    
    # Check if username or email exists (Parallel check)
    existing_user_task = db.users.find_one({"username": user.username})
    existing_email_task = db.users.find_one({"email": user.email})
    
    if await existing_user_task:
        raise HTTPException(status_code=400, detail="Username already registered")
    if await existing_email_task:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    # Generate OTP
    from auth import generate_otp, send_otp_email
    otp_code, otp_secret = generate_otp()
    
    # Create user doc (inactive until OTP verified)
    user_doc = {
        "username": user.username,
        "email": user.email,
        "created_at": datetime.utcnow(),
        "is_active": False,  # Pending verification
        "role": "client",
        "plan": "free",
        "otp_secret": otp_secret
    }
    
    await db.users.insert_one(user_doc)
    
    # Send email in background to avoid blocking
    background_tasks.add_task(send_otp_email, user.email, otp_code)
    
    return {"message": "Signup successful. Verification code sent to your email.", "username": user.username}


@router.post("/login", response_model=dict)
async def login(user: UserLogin, background_tasks: BackgroundTasks):
    """
    Initiate login - Verify credentials and send OTP via email (background task).
    Special handling for hardcoded admin (mohak@gmail.com).
    """
    # Hardcoded Admin Login (by username or email)
    if user.username_or_email.lower() in ("mohak@gmail.com", "mohak"):
        access_token = create_access_token(
            data={"sub": "mohak@gmail.com", "user_id": "admin_id", "role": "superadmin"}
        )
        refresh_token = create_refresh_token(
            data={"sub": "mohak@gmail.com", "user_id": "admin_id", "role": "superadmin"}
        )
        return {
            "message": "Login successful",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "username": "mohak@gmail.com",
            "role": "superadmin"
        }

    db = get_database()
    # Look up by username OR email
    identifier = user.username_or_email
    db_user = await db.users.find_one({
        "$or": [{"username": identifier}, {"email": identifier}]
    })
    
    # Auto-register if user not found and input looks like an email
    if not db_user:
        if "@" in identifier:
            # Auto-create user from email
            email = identifier.lower().strip()
            username = email.split("@")[0]
            
            # Ensure unique username (append numbers if needed)
            base_username = username
            counter = 1
            while await db.users.find_one({"username": username}):
                username = f"{base_username}{counter}"
                counter += 1
            
            from auth import generate_otp, send_otp_email
            otp_code, otp_secret = generate_otp()
            
            user_doc = {
                "username": username,
                "email": email,
                "created_at": datetime.utcnow(),
                "is_active": False,
                "role": "client",
                "plan": "free",
                "otp_secret": otp_secret
            }
            await db.users.insert_one(user_doc)
            
            background_tasks.add_task(send_otp_email, email, otp_code)
            return {"message": "Account created! Verification code sent to your email.", "username": username}
        else:
            raise HTTPException(status_code=404, detail="Username not found. Try logging in with your email instead.")
        
    # Generate and send OTP
    from auth import generate_otp, send_otp_email
    otp_code, otp_secret = generate_otp()
    
    # Update user's secret
    await db.users.update_one(
        {"_id": db_user["_id"]},
        {"$set": {"otp_secret": otp_secret}}
    )
    
    # Send email in background
    background_tasks.add_task(send_otp_email, db_user["email"], otp_code)
    
    return {"message": "Verification code sent to your email.", "username": db_user["username"]}


from models.user import VerifyOTP

@router.post("/verify-otp", response_model=Token)
async def verify_otp(data: VerifyOTP):
    """
    Verify OTP and issue JWT tokens
    """
    db = get_database()
    db_user = await db.users.find_one({"username": data.username})
    
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")
        
    from auth import verify_otp_code
    
    if not db_user.get("otp_secret"):
        raise HTTPException(status_code=400, detail="No OTP pending")
        
    if not verify_otp_code(db_user["otp_secret"], data.otp):
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")
        
    # Activate user and clear secret
    await db.users.update_one(
        {"_id": db_user["_id"]},
        {"$set": {"is_active": True, "otp_secret": None}}
    )
    
    # Issue tokens
    access_token = create_access_token(
        data={"sub": db_user["username"], "user_id": str(db_user["_id"])}
    )
    refresh_token = create_refresh_token(
        data={"sub": db_user["username"], "user_id": str(db_user["_id"])}
    )
    
    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer"
    )


from pydantic import BaseModel

class RefreshRequest(BaseModel):
    refresh_token: str

@router.post("/refresh", response_model=Token)
async def refresh_access_token(body: RefreshRequest):
    """
    Refresh access token using a refresh token.
    TEAM_001: Bug fix — token was previously a plain query param (exposed in
    logs/history). Now received as JSON body.

    Request body: {"refresh_token": "<token>"}
    """
    payload = await verify_refresh_token(body.refresh_token)

    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Create new tokens
    access_token = create_access_token(
        data={"sub": payload["sub"], "user_id": payload["user_id"]}
    )
    new_refresh_token = create_refresh_token(
        data={"sub": payload["sub"], "user_id": payload["user_id"]}
    )

    return Token(
        access_token=access_token,
        refresh_token=new_refresh_token,
        token_type="bearer"
    )


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(current_user: dict = Depends(get_current_user)):
    """
    Get current logged-in user information
    """
    current_user["id"] = str(current_user["_id"])
    return UserResponse(**current_user)


@router.get("/usage", tags=["User Stats"])
async def get_usage_stats(request: Request, current_user: dict = Depends(get_current_user)):
    """
    Get detailed usage statistics for the current user
    Includes both user quota and IP quota (anti-abuse tracking)
    """
    from datetime import datetime, timedelta
    from custom_rate_limit import get_quota_status, PLAN_LIMITS, IP_LIMIT
    
    db = get_database()
    user_id = current_user["_id"]
    ip_address = request.client.host
    plan = current_user.get('plan', 'free')
    
    # Get current quota status
    quota_status = await get_quota_status(db, user_id, ip_address, plan)
    
    # Get total all-time usage from logs
    total_usage = await db.usage_logs.count_documents({"user_id": user_id})
    
    # Get usage for last 7 days from logs
    week_ago = datetime.utcnow() - timedelta(days=7)
    weekly_usage = await db.usage_logs.count_documents({
        "user_id": user_id,
        "timestamp": {"$gte": week_ago}
    })
    
    return {
        "user": current_user.get('username'),
        "email": current_user.get('email'),
        "plan": plan,
        "daily_limit": quota_status["user_quota_limit"],
        "today_usage": quota_status["user_quota_used"],
        "remaining_today": quota_status["user_quota_remaining"],
        "weekly_usage": weekly_usage,
        "total_usage": total_usage,
        "member_since": current_user.get('created_at'),
        "is_active": current_user.get('is_active', True),
        # Anti-abuse info
        "ip_address": ip_address,
        "ip_quota_used": quota_status["ip_quota_used"],
        "ip_quota_limit": quota_status["ip_quota_limit"],
        "ip_quota_remaining": quota_status["ip_quota_remaining"]
    }


@router.post("/logout")
async def logout(current_user: dict = Depends(get_current_user)):
    """
    Logout (client should delete tokens)

    Note: JWT tokens are stateless, so logout is handled client-side.
    This endpoint is provided for consistency.
    """
    return {"message": "Successfully logged out. Please delete your tokens."}


@router.post("/request-api-key")
async def request_api_key(current_user: dict = Depends(get_current_user)):
    """
    Flag that the current user has requested an API key. Staff see this flag
    on the user's admin profile and can generate one via the existing
    /api/keys/generate/{user_id} flow.
    """
    db = get_database()
    await db.users.update_one(
        {"_id": current_user["_id"]},
        {"$set": {"api_key_requested": True}}
    )
    return {"message": "API key request received. Our team will follow up shortly."}
