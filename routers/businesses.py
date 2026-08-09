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
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends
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

    token = create_business_token(str(business["_id"]))
    return {"access_token": token, "token_type": "bearer", "business": _serialize_business(business)}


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
    token = create_business_token(str(business["_id"]))
    return {"access_token": token, "token_type": "bearer", "business": _serialize_business(updated), "api_key": new_key}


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
    return {
        "business": _serialize_business(business),
        "api_key": api_key_data,
        "customer_usage": [],
        "recent_logs": [],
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
