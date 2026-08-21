"""
Business accounts — lead-driven approval flow, login, dashboard, wallet.

Auth is a separate JWT scheme from the regular user/admin one (see
get_current_business below): businesses aren't rows in `users`, they're a
distinct `businesses` collection with their own bearer token, matching the
frontend's separate business_access_token storage (src/lib/api.ts).
"""
import os
import secrets
import hashlib
from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Depends, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from jose import jwt, JWTError
from bson import ObjectId

from database import get_database
from auth import get_password_hash, verify_password, SECRET_KEY, ALGORITHM

router = APIRouter(prefix="/api/businesses", tags=["Businesses"])

security = HTTPBearer()

BUSINESS_TOKEN_EXPIRE_DAYS = 7


def _serialize_business(doc: dict) -> dict:
    return {
        "_id": str(doc["_id"]),
        "business_name": doc.get("business_name", ""),
        "contact_name": doc.get("contact_name", ""),
        "email": doc.get("email", ""),
        "website": doc.get("website"),
        "app_url": doc.get("app_url"),
        "business_type": doc.get("business_type"),
        "status": doc.get("status", "pending"),
        "plan": doc.get("plan", "business"),
        "wallet_balance": doc.get("wallet_balance", 0),
        "total_wallet_spent": doc.get("total_wallet_spent", 0),
        "created_at": doc["created_at"].isoformat() if doc.get("created_at") else None,
    }


def create_business_token(business_id: str) -> str:
    expire = datetime.utcnow() + timedelta(days=BUSINESS_TOKEN_EXPIRE_DAYS)
    payload = {"sub": business_id, "type": "business_access", "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


async def get_current_business(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "business_access":
            raise HTTPException(status_code=401, detail="Invalid business token")
        business_id = payload.get("sub")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    db = get_database()
    try:
        oid = ObjectId(business_id)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid business token")

    business = await db.businesses.find_one({"_id": oid})
    if not business:
        raise HTTPException(status_code=401, detail="Business account not found")
    if business.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="This business account has been suspended")
    return business


async def record_business_key_usage(business_id: ObjectId, key_id, price_per_call: float):
    """Increment key/business usage counters and deduct the wallet. Mirrors
    platform_keys.py's record_platform_key_usage, but wallet-billed instead
    of just a counter, since businesses pay per generation."""
    db = get_database()
    now = datetime.utcnow()
    await db.business_api_keys.update_one(
        {"_id": key_id},
        {
            "$inc": {
                "total_calls": 1, "used_this_month": 1, "total_successes": 1,
                "spent_this_month": price_per_call, "total_spent": price_per_call,
            },
            "$set": {"last_used": now},
        },
    )
    await db.businesses.update_one(
        {"_id": business_id},
        {"$inc": {"wallet_balance": -price_per_call, "total_wallet_spent": price_per_call}},
    )


def _gen_api_key():
    """Returns (plaintext, key_hash, key_prefix). Only the hash is stored."""
    plaintext = f"vton_bk_{secrets.token_urlsafe(32)}"
    key_hash = hashlib.sha256(plaintext.encode()).hexdigest()
    prefix = plaintext[:14]
    return plaintext, key_hash, prefix


async def _create_api_key_for_business(db, business_id, price_per_call=0.0, monthly_limit=None, website_url=""):
    """Creates (or replaces) the single API key a business owns."""
    plaintext, key_hash, prefix = _gen_api_key()
    doc = {
        "business_id": business_id,
        "name": "Default key",
        "website_url": website_url,
        "monthly_limit": monthly_limit,
        "used_this_month": 0,
        "total_calls": 0,
        "total_successes": 0,
        "price_per_call": price_per_call,
        "spent_this_month": 0,
        "total_spent": 0,
        "last_used": None,
        "is_active": True,
        "key_prefix": prefix,
        "key_hash": key_hash,
        "notes": "",
        "created_at": datetime.utcnow(),
    }
    existing = await db.business_api_keys.find_one({"business_id": business_id})
    if existing:
        doc["notes"] = existing.get("notes", "")
        await db.business_api_keys.update_one({"_id": existing["_id"]}, {"$set": doc})
    else:
        await db.business_api_keys.insert_one(doc)
    return plaintext


# ── Models ──────────────────────────────────────────────────────────────────

class BusinessRegistration(BaseModel):
    business_name: str
    contact_name: str
    email: str
    phone: Optional[str] = ""
    website: Optional[str] = ""
    app_url: Optional[str] = ""
    business_type: str
    monthly_volume: str
    use_case: str
    notes: Optional[str] = ""


class BusinessSignup(BusinessRegistration):
    password: str


class BusinessLoginRequest(BaseModel):
    email: str
    password: str


class BusinessSetupPasswordRequest(BaseModel):
    token: str
    temporary_password: str
    password: str


class WalletAmount(BaseModel):
    amount: float


class VerifyPaymentRequest(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


# ── Public: lead registration (the "Request Access" form) ──────────────────

@router.post("/register")
async def register_business(data: BusinessRegistration):
    db = get_database()
    now = datetime.utcnow()
    doc = data.model_dump()
    doc.update({
        "status": "new",
        "admin_notes": "",
        "notification_sent": False,
        "notification_error": None,
        "created_at": now,
        "updated_at": now,
    })
    result = await db.business_leads.insert_one(doc)
    return {"success": True, "id": str(result.inserted_id), "message": "Request received. Our team will review and reach out."}


# ── Public: self-serve signup (kept for API parity; current UI only uses register) ──

@router.post("/auth/signup")
async def business_signup(data: BusinessSignup):
    db = get_database()
    existing = await db.businesses.find_one({"email": data.email.lower()})
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists")
    now = datetime.utcnow()
    doc = data.model_dump(exclude={"password"})
    doc.update({
        "email": data.email.lower(),
        "hashed_password": get_password_hash(data.password),
        "status": "pending",
        "plan": "business",
        "wallet_balance": 0,
        "total_wallet_spent": 0,
        "created_at": now,
    })
    result = await db.businesses.insert_one(doc)
    return {"success": True, "id": str(result.inserted_id), "message": "Account created. Pending admin approval."}


# ── Public: login ────────────────────────────────────────────────────────────

@router.post("/auth/login")
async def business_login(data: BusinessLoginRequest):
    db = get_database()
    business = await db.businesses.find_one({"email": data.email.lower()})
    if not business or not business.get("hashed_password"):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not verify_password(data.password, business["hashed_password"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if business.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="This business account has been suspended")

    business_id_str = str(business["_id"])
    token = create_business_token(business_id_str)
    refresh_token = create_business_refresh_token(business_id_str)
    return {"access_token": token, "refresh_token": refresh_token, "token_type": "bearer", "business": _serialize_business(business)}


# ── Public: setup-password (activation link from the approval email) ───────

@router.post("/auth/setup-password")
async def setup_password(data: BusinessSetupPasswordRequest):
    db = get_database()
    business = await db.businesses.find_one({"setup_token": data.token})
    if not business:
        raise HTTPException(status_code=400, detail="Invalid or expired setup link")
    if business.get("setup_token_expires") and business["setup_token_expires"] < datetime.utcnow():
        raise HTTPException(status_code=400, detail="This setup link has expired")

    temp_hash = business.get("temp_password_hash")
    if not temp_hash or not verify_password(data.temporary_password, temp_hash):
        raise HTTPException(status_code=401, detail="Incorrect temporary password")
    if len(data.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")

    # Issue the real API key now — whatever was shown to the admin at approval
    # time was a preview only and is invalidated by this.
    new_key = await _create_api_key_for_business(
        db, business["_id"],
        price_per_call=business.get("_pending_price_per_call", 0.0),
        monthly_limit=business.get("_pending_monthly_limit"),
    )

    await db.businesses.update_one(
        {"_id": business["_id"]},
        {
            "$set": {"hashed_password": get_password_hash(data.password), "status": "active"},
            "$unset": {
                "setup_token": "", "setup_token_expires": "", "temp_password_hash": "",
                "_pending_price_per_call": "", "_pending_monthly_limit": "",
            },
        },
    )
    updated = await db.businesses.find_one({"_id": business["_id"]})
    business_id_str = str(business["_id"])
    token = create_business_token(business_id_str)
    refresh_token = create_business_refresh_token(business_id_str)
    return {"access_token": token, "refresh_token": refresh_token, "token_type": "bearer", "business": _serialize_business(updated), "api_key": new_key}


# ── Authenticated business endpoints ────────────────────────────────────────

@router.get("/me")
async def get_me(business: dict = Depends(get_current_business)):
    return _serialize_business(business)


@router.get("/dashboard")
async def get_dashboard(business: dict = Depends(get_current_business)):
    db = get_database()
    key_doc = await db.business_api_keys.find_one({"business_id": business["_id"]})
    api_key_data = None
    if key_doc:
        api_key_data = {
            "id": str(key_doc["_id"]),
            "name": key_doc.get("name", ""),
            "website_url": key_doc.get("website_url"),
            "monthly_limit": key_doc.get("monthly_limit"),
            "used_this_month": key_doc.get("used_this_month", 0),
            "total_calls": key_doc.get("total_calls", 0),
            "total_successes": key_doc.get("total_successes", 0),
            "price_per_call": key_doc.get("price_per_call", 0),
            "spent_this_month": key_doc.get("spent_this_month", 0),
            "total_spent": key_doc.get("total_spent", 0),
            "last_used": key_doc["last_used"].isoformat() if key_doc.get("last_used") else None,
            "is_active": key_doc.get("is_active", True),
            "key_prefix": key_doc.get("key_prefix"),
            "wallet_balance": business.get("wallet_balance", 0),
        }
    business_id_str = str(business["_id"])

    customer_pipeline = [
        {"$match": {"business_id": business_id_str}},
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
        # A log row is only ever written on a successful generation today, so
        # calls == successes — same simplification the individual-user path
        # already makes for its own usage counters.
        customer_usage.append({
            "customer_id": row["_id"] or "unknown",
            "customer_email": None,
            "customer_name": None,
            "calls": row["calls"],
            "successes": row["calls"],
            "last_used": row["last_used"].isoformat() if row.get("last_used") else None,
        })

    recent_logs = []
    async for log in db.usage_logs.find({"business_id": business_id_str}).sort("timestamp", -1).limit(20):
        log["_id"] = str(log["_id"])
        if log.get("timestamp"):
            log["timestamp"] = log["timestamp"].isoformat()
        recent_logs.append(log)

    return {
        "business": _serialize_business(business),
        "api_key": api_key_data,
        "customer_usage": customer_usage,
        "recent_logs": recent_logs,
    }


@router.post("/api-key/regenerate")
async def regenerate_api_key(business: dict = Depends(get_current_business)):
    db = get_database()
    existing = await db.business_api_keys.find_one({"business_id": business["_id"]})
    price = existing.get("price_per_call", 0) if existing else 0
    limit = existing.get("monthly_limit") if existing else None
    url = existing.get("website_url", "") if existing else ""
    plaintext = await _create_api_key_for_business(db, business["_id"], price_per_call=price, monthly_limit=limit, website_url=url)
    key_doc = await db.business_api_keys.find_one({"business_id": business["_id"]})
    return {"api_key": plaintext, "key_prefix": key_doc["key_prefix"]}


@router.post("/wallet/top-up")
async def wallet_top_up(data: WalletAmount, business: dict = Depends(get_current_business)):
    if data.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    db = get_database()
    await db.businesses.update_one({"_id": business["_id"]}, {"$inc": {"wallet_balance": data.amount}})
    await db.business_wallet_transactions.insert_one({
        "business_id": business["_id"], "type": "topup", "amount": data.amount,
        "created_at": datetime.utcnow(),
    })
    updated = await db.businesses.find_one({"_id": business["_id"]})
    return {"success": True, "wallet_balance": updated.get("wallet_balance", 0)}


@router.post("/wallet/create-order")
async def create_wallet_order(data: WalletAmount, business: dict = Depends(get_current_business)):
    key_id = os.getenv("RAZORPAY_KEY_ID")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        raise HTTPException(status_code=503, detail="Payment gateway not configured on this server (set RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET)")
    if data.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")

    import razorpay
    client = razorpay.Client(auth=(key_id, key_secret))
    order = client.order.create({
        "amount": int(round(data.amount * 100)),
        "currency": "INR",
        "notes": {"business_id": str(business["_id"])},
    })
    return {"order_id": order["id"], "amount": data.amount, "currency": "INR", "key_id": key_id}


@router.post("/wallet/verify-payment")
async def verify_wallet_payment(data: VerifyPaymentRequest, business: dict = Depends(get_current_business)):
    key_id = os.getenv("RAZORPAY_KEY_ID")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        raise HTTPException(status_code=503, detail="Payment gateway not configured on this server")

    import razorpay
    client = razorpay.Client(auth=(key_id, key_secret))
    try:
        client.utility.verify_payment_signature({
            "razorpay_order_id": data.razorpay_order_id,
            "razorpay_payment_id": data.razorpay_payment_id,
            "razorpay_signature": data.razorpay_signature,
        })
    except razorpay.errors.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Payment signature verification failed")

    db = get_database()
    payment = client.payment.fetch(data.razorpay_payment_id)
    amount = payment["amount"] / 100
    await db.businesses.update_one({"_id": business["_id"]}, {"$inc": {"wallet_balance": amount}})
    await db.business_wallet_transactions.insert_one({
        "business_id": business["_id"], "type": "topup", "amount": amount,
        "razorpay_payment_id": data.razorpay_payment_id, "created_at": datetime.utcnow(),
    })
    updated = await db.businesses.find_one({"_id": business["_id"]})
    return {"success": True, "wallet_balance": updated.get("wallet_balance", 0)}


@router.get("/wallet/transactions")
async def wallet_transactions(business: dict = Depends(get_current_business)):
    db = get_database()
    cursor = db.business_wallet_transactions.find({"business_id": business["_id"]}).sort("created_at", -1).limit(100)
    txns = []
    async for t in cursor:
        t["_id"] = str(t["_id"])
        t["business_id"] = str(t["business_id"])
        if t.get("created_at"):
            t["created_at"] = t["created_at"].isoformat()
        txns.append(t)
    return {"transactions": txns}


@router.get("/usage-timeseries")
async def business_usage_timeseries(
    granularity: Literal["hour", "day"] = Query("hour"),
    range: Literal["24h", "7d", "30d"] = Query("24h"),
    business: dict = Depends(get_current_business),
):
    from routers.analytics import _bucketed_series
    return await _bucketed_series({"business_id": str(business["_id"])}, granularity, range)


# ── Business Pricing & Volume Tiers ─────────────────────────────────────────

class BusinessPricingUpgradeRequest(BaseModel):
    desired_volume: str
    desired_tier: Optional[str] = ""
    use_case: Optional[str] = ""
    notes: Optional[str] = ""


@router.get("/pricing")
async def get_business_account_pricing(business: dict = Depends(get_current_business)):
    from routers.pricing import BUSINESS_TIERS, WALLET_BONUS_TIERS
    db = get_database()
    key_doc = await db.business_api_keys.find_one({"business_id": business["_id"]})
    current_rate = key_doc.get("price_per_call", 5.0) if key_doc else 5.0
    used_month = key_doc.get("used_this_month", 0) if key_doc else 0
    total_calls = key_doc.get("total_calls", 0) if key_doc else 0
    wallet_balance = business.get("wallet_balance", 0)

    # Determine current tier based on current rate or volume
    current_tier_id = "starter_payg"
    if current_rate <= 1.75:
        current_tier_id = "enterprise"
    elif current_rate <= 2.50:
        current_tier_id = "scale"
    elif current_rate <= 3.50:
        current_tier_id = "growth"

    return {
        "business_id": str(business["_id"]),
        "business_name": business.get("business_name", ""),
        "currency": "INR",
        "currency_symbol": "₹",
        "current_rate_per_call": current_rate,
        "current_tier_id": current_tier_id,
        "used_this_month": used_month,
        "total_calls": total_calls,
        "wallet_balance": wallet_balance,
        "tiers": BUSINESS_TIERS,
        "wallet_bonuses": WALLET_BONUS_TIERS,
        "estimated_spent_this_month": used_month * current_rate,
    }


@router.post("/pricing/request-upgrade")
async def request_business_pricing_upgrade(
    data: BusinessPricingUpgradeRequest,
    business: dict = Depends(get_current_business)
):
    db = get_database()
    now = datetime.utcnow()
    lead_doc = {
        "business_id": str(business["_id"]),
        "business_name": business.get("business_name", ""),
        "contact_name": business.get("contact_name", ""),
        "email": business.get("email", ""),
        "phone": business.get("phone", ""),
        "website": business.get("website", ""),
        "desired_volume": data.desired_volume,
        "desired_tier": data.desired_tier,
        "use_case": data.use_case,
        "notes": data.notes,
        "type": "tier_upgrade_request",
        "status": "new",
        "created_at": now,
        "updated_at": now,
    }
    result = await db.business_leads.insert_one(lead_doc)
    return {
        "success": True,
        "id": str(result.inserted_id),
        "message": "Upgrade request submitted successfully. Our team will review your volume and update your account rate.",
    }


# ── Password change / forgot / reset ────────────────────────────────────────

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


def _send_business_token_email(to_email: str, subject: str, heading: str, body_html: str, link: str):
    """Shared mock-when-unconfigured SMTP pattern, mirrors
    business_leads_admin.py's send_business_approval_email."""
    smtp_server = os.getenv("SMTP_SERVER")
    smtp_port = os.getenv("SMTP_PORT")
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    if smtp_user:
        smtp_user = smtp_user.strip()
    if smtp_password:
        smtp_password = smtp_password.strip()
    if smtp_server:
        smtp_server = smtp_server.strip()

    if not all([smtp_server, smtp_port, smtp_user, smtp_password]):
        print(f"\n[MOCK EMAIL] To: {to_email}")
        print(f"[MOCK EMAIL] Subject: {subject}")
        print(f"[MOCK EMAIL] Link: {link}\n")
        return True

    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart
    try:
        msg = MIMEMultipart()
        msg["From"] = os.getenv("SMTP_FROM", smtp_user)
        msg["To"] = to_email
        msg["Subject"] = subject
        html = f"""
        <html><body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2 style="color: #0099b8;">{heading}</h2>
            {body_html}
            <p><a href="{link}">{link}</a></p>
        </body></html>
        """
        msg.attach(MIMEText(html, "html"))
        server = smtplib.SMTP(smtp_server, int(smtp_port))
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)
        server.quit()
        return True
    except Exception as e:
        print(f"Failed to send email: {e}")
        return False


@router.post("/auth/change-password")
async def change_password(data: ChangePasswordRequest, business: dict = Depends(get_current_business)):
    if not business.get("hashed_password") or not verify_password(data.current_password, business["hashed_password"]):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    if len(data.new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters")
    db = get_database()
    await db.businesses.update_one(
        {"_id": business["_id"]},
        {"$set": {"hashed_password": get_password_hash(data.new_password)}},
    )
    return {"success": True}


@router.post("/auth/forgot-password")
async def forgot_password(data: ForgotPasswordRequest):
    db = get_database()
    business = await db.businesses.find_one({"email": data.email.lower()})
    # Always return success — don't leak whether the email exists.
    if business:
        reset_token = secrets.token_urlsafe(32)
        await db.businesses.update_one(
            {"_id": business["_id"]},
            {"$set": {
                "reset_token": reset_token,
                "reset_token_expires": datetime.utcnow() + timedelta(hours=1),
            }},
        )
        frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000")
        link = f"{frontend_url}/business/reset-password?token={reset_token}"
        _send_business_token_email(
            business["email"], "Reset your MEFIT business password",
            "Password reset requested",
            "<p>We received a request to reset your MEFIT business account password. This link expires in 1 hour.</p>",
            link,
        )
    return {"success": True}


@router.post("/auth/reset-password")
async def reset_password(data: ResetPasswordRequest):
    db = get_database()
    business = await db.businesses.find_one({"reset_token": data.token})
    if not business:
        raise HTTPException(status_code=400, detail="Invalid or expired reset link")
    if business.get("reset_token_expires") and business["reset_token_expires"] < datetime.utcnow():
        raise HTTPException(status_code=400, detail="This reset link has expired")
    if len(data.new_password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")

    await db.businesses.update_one(
        {"_id": business["_id"]},
        {
            "$set": {"hashed_password": get_password_hash(data.new_password)},
            "$unset": {"reset_token": "", "reset_token_expires": ""},
        },
    )
    return {"success": True}


# ── Email change ─────────────────────────────────────────────────────────────

class ChangeEmailRequest(BaseModel):
    new_email: str
    password: str


class ConfirmEmailChangeRequest(BaseModel):
    token: str


@router.post("/change-email")
async def change_email(data: ChangeEmailRequest, business: dict = Depends(get_current_business)):
    if not business.get("hashed_password") or not verify_password(data.password, business["hashed_password"]):
        raise HTTPException(status_code=401, detail="Incorrect password")
    db = get_database()
    new_email = data.new_email.lower()
    existing = await db.businesses.find_one({"email": new_email})
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists")

    token = secrets.token_urlsafe(32)
    await db.businesses.update_one(
        {"_id": business["_id"]},
        {"$set": {
            "pending_email": new_email,
            "email_change_token": token,
            "email_change_token_expires": datetime.utcnow() + timedelta(hours=24),
        }},
    )
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000")
    link = f"{frontend_url}/business/confirm-email-change?token={token}"
    _send_business_token_email(
        new_email, "Confirm your new MEFIT email address",
        "Confirm email change",
        f"<p>Confirm this address to finish changing the login email for {business.get('business_name', 'your business')}. This link expires in 24 hours.</p>",
        link,
    )
    return {"success": True, "message": "Verification link sent to the new email address"}


@router.post("/confirm-email-change")
async def confirm_email_change(data: ConfirmEmailChangeRequest):
    db = get_database()
    business = await db.businesses.find_one({"email_change_token": data.token})
    if not business:
        raise HTTPException(status_code=400, detail="Invalid or expired confirmation link")
    if business.get("email_change_token_expires") and business["email_change_token_expires"] < datetime.utcnow():
        raise HTTPException(status_code=400, detail="This confirmation link has expired")

    new_email = business.get("pending_email")
    if not new_email:
        raise HTTPException(status_code=400, detail="No pending email change found")

    await db.businesses.update_one(
        {"_id": business["_id"]},
        {
            "$set": {"email": new_email},
            "$unset": {"pending_email": "", "email_change_token": "", "email_change_token_expires": ""},
        },
    )
    return {"success": True}


# ── Session refresh ──────────────────────────────────────────────────────────

BUSINESS_REFRESH_TOKEN_EXPIRE_DAYS = 30


def create_business_refresh_token(business_id: str) -> str:
    expire = datetime.utcnow() + timedelta(days=BUSINESS_REFRESH_TOKEN_EXPIRE_DAYS)
    payload = {"sub": business_id, "type": "business_refresh", "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


class BusinessRefreshRequest(BaseModel):
    refresh_token: str


@router.post("/auth/refresh")
async def refresh_business_token(data: BusinessRefreshRequest):
    try:
        payload = jwt.decode(data.refresh_token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "business_refresh":
            raise HTTPException(status_code=401, detail="Invalid refresh token")
        business_id = payload.get("sub")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    db = get_database()
    try:
        business = await db.businesses.find_one({"_id": ObjectId(business_id)})
    except Exception:
        business = None
    if not business:
        raise HTTPException(status_code=401, detail="Business account not found")
    if business.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="This business account has been suspended")

    return {
        "access_token": create_business_token(business_id),
        "refresh_token": create_business_refresh_token(business_id),
        "token_type": "bearer",
    }
