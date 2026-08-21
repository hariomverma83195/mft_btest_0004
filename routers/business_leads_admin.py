"""
Admin endpoints for business leads (pre-approval) and business accounts
(post-approval), under /api/admin/business-leads.
"""
import os
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel
from bson import ObjectId

from database import get_database
from auth import get_password_hash
from routers.admin import require_staff
from routers.businesses import _serialize_business, _create_api_key_for_business, _gen_api_key

router = APIRouter(prefix="/api/admin/business-leads", tags=["Admin — Business Leads"])


def _serialize_lead(doc: dict) -> dict:
    return {
        "_id": str(doc["_id"]),
        "business_name": doc.get("business_name", ""),
        "contact_name": doc.get("contact_name", ""),
        "email": doc.get("email", ""),
        "phone": doc.get("phone"),
        "website": doc.get("website"),
        "app_url": doc.get("app_url"),
        "business_type": doc.get("business_type", ""),
        "monthly_volume": doc.get("monthly_volume", ""),
        "use_case": doc.get("use_case", ""),
        "notes": doc.get("notes"),
        "admin_notes": doc.get("admin_notes"),
        "status": doc.get("status", "new"),
        "notification_sent": doc.get("notification_sent", False),
        "notification_error": doc.get("notification_error"),
        "created_at": doc["created_at"].isoformat() if doc.get("created_at") else None,
        "updated_at": doc["updated_at"].isoformat() if doc.get("updated_at") else None,
    }


def send_business_approval_email(to_email: str, business_name: str, temp_password: str, setup_link: str):
    """Mirrors auth.send_otp_email's mock-when-unconfigured pattern."""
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
        print("[MOCK EMAIL] Subject: Your MEFIT business account is approved")
        print(f"[MOCK EMAIL] Setup link: {setup_link}")
        print(f"[MOCK EMAIL] Temporary password: {temp_password}\n")
        return True, None

    import smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart
    try:
        msg = MIMEMultipart()
        msg["From"] = os.getenv("SMTP_FROM", smtp_user)
        msg["To"] = to_email
        msg["Subject"] = "Your MEFIT business account is approved"
        body = f"""
        <html><body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2 style="color: #0099b8;">Welcome to MEFIT, {business_name}</h2>
            <p>Your business account has been approved.</p>
            <p>Temporary password: <b>{temp_password}</b></p>
            <p><a href="{setup_link}">Activate your account</a></p>
        </body></html>
        """
        msg.attach(MIMEText(body, "html"))
        server = smtplib.SMTP(smtp_server, int(smtp_port))
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)
        server.quit()
        return True, None
    except Exception as e:
        return False, str(e)


class UpdateLeadRequest(BaseModel):
    status: Optional[str] = None
    admin_notes: Optional[str] = None


class ApproveLeadRequest(BaseModel):
    monthly_limit: Optional[int] = 0
    price_per_call: Optional[float] = 0.0
    wallet_balance: Optional[float] = 0.0
    admin_notes: Optional[str] = None


class CreateBusinessAccountRequest(BaseModel):
    business_name: str
    contact_name: str
    email: str
    password: str
    phone: Optional[str] = ""
    website: Optional[str] = ""
    app_url: Optional[str] = ""
    business_type: Optional[str] = ""
    monthly_volume: Optional[str] = ""
    wallet_balance: Optional[float] = 0.0
    price_per_call: Optional[float] = 0.0
    notes: Optional[str] = ""


class UpdateBusinessAccountRequest(BaseModel):
    business_name: Optional[str] = None
    contact_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    app_url: Optional[str] = None
    business_type: Optional[str] = None
    monthly_volume: Optional[str] = None
    status: Optional[str] = None
    wallet_balance: Optional[float] = None
    price_per_call: Optional[float] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None
    email_verified: Optional[bool] = None
    url_verified: Optional[bool] = None


# ── Leads ─────────────────────────────────────────────────────────────────

@router.get("")
async def list_leads(status_filter: Optional[str] = Query(None), current_user: dict = Depends(require_staff)):
    db = get_database()
    query = {} if not status_filter or status_filter == "all" else {"status": status_filter}
    leads = [_serialize_lead(l) async for l in db.business_leads.find(query).sort("created_at", -1)]
    return {"leads": leads, "total": len(leads)}


@router.put("/{lead_id}")
async def update_lead(lead_id: str, data: UpdateLeadRequest, current_user: dict = Depends(require_staff)):
    db = get_database()
    update = {k: v for k, v in data.model_dump(exclude_unset=True).items() if v is not None}
    update["updated_at"] = datetime.utcnow()
    result = await db.business_leads.update_one({"_id": ObjectId(lead_id)}, {"$set": update})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"success": True, "message": "Lead updated"}


@router.post("/{lead_id}/approve")
async def approve_lead(lead_id: str, data: ApproveLeadRequest, current_user: dict = Depends(require_staff)):
    db = get_database()
    lead = await db.business_leads.find_one({"_id": ObjectId(lead_id)})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    existing = await db.businesses.find_one({"email": lead["email"].lower()})
    if existing:
        raise HTTPException(status_code=400, detail="A business account with this email already exists")

    temp_password = secrets.token_urlsafe(9)
    setup_token = secrets.token_urlsafe(32)
    now = datetime.utcnow()

    business_doc = {
        "business_name": lead["business_name"],
        "contact_name": lead["contact_name"],
        "email": lead["email"].lower(),
        "phone": lead.get("phone", ""),
        "website": lead.get("website", ""),
        "app_url": lead.get("app_url", ""),
        "business_type": lead.get("business_type", ""),
        "monthly_volume": lead.get("monthly_volume", ""),
        "hashed_password": None,
        "status": "pending_setup",
        "plan": "business",
        "wallet_balance": data.wallet_balance or 0,
        "total_wallet_spent": 0,
        "temp_password_hash": get_password_hash(temp_password),
        "setup_token": setup_token,
        "setup_token_expires": now + timedelta(days=14),
        "_pending_price_per_call": data.price_per_call or 0,
        "_pending_monthly_limit": data.monthly_limit or None,
        "created_at": now,
    }
    await db.businesses.insert_one(business_doc)

    # Preview key shown to the admin now. The business owner gets a fresh,
    # real one from /auth/setup-password, which invalidates this preview.
    preview_key, _, _ = _gen_api_key()

    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000")
    setup_link = f"{frontend_url}/business/setup-password?token={setup_token}"

    sent, err = send_business_approval_email(lead["email"], lead["business_name"], temp_password, setup_link)

    await db.business_leads.update_one(
        {"_id": lead["_id"]},
        {"$set": {
            "status": "qualified",
            "admin_notes": data.admin_notes if data.admin_notes is not None else lead.get("admin_notes", ""),
            "notification_sent": sent,
            "notification_error": err,
            "updated_at": now,
        }},
    )

    return {"success": True, "message": "Business approved", "setup_link": setup_link, "api_key": preview_key}


@router.delete("/{lead_id}")
async def delete_lead(lead_id: str, current_user: dict = Depends(require_staff)):
    db = get_database()
    result = await db.business_leads.delete_one({"_id": ObjectId(lead_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"success": True, "message": "Lead deleted"}


# ── Accounts ─────────────────────────────────────────────────────────────

async def _serialize_account_with_key(db, doc: dict) -> dict:
    base = _serialize_business(doc)
    base["phone"] = doc.get("phone", "")
    base["monthly_volume"] = doc.get("monthly_volume", "")
    base["wallet_balance"] = doc.get("wallet_balance", 0)
    base["total_wallet_spent"] = doc.get("total_wallet_spent", 0)
    base["email_verified"] = doc.get("email_verified", False)
    base["url_verified"] = doc.get("url_verified", False)
    base["email_verified_at"] = doc["email_verified_at"].isoformat() if doc.get("email_verified_at") else None
    base["url_verified_at"] = doc["url_verified_at"].isoformat() if doc.get("url_verified_at") else None
    key_doc = await db.business_api_keys.find_one({"business_id": doc["_id"]})
    base["api_key"] = None
    if key_doc:
        base["api_key"] = {
            "id": str(key_doc["_id"]),
            "name": key_doc.get("name", ""),
            "key_prefix": key_doc.get("key_prefix"),
            "website_url": key_doc.get("website_url"),
            "price_per_call": key_doc.get("price_per_call", 0),
            "total_calls": key_doc.get("total_calls", 0),
            "total_successes": key_doc.get("total_successes", 0),
            "used_this_month": key_doc.get("used_this_month", 0),
            "monthly_limit": key_doc.get("monthly_limit"),
            "last_used": key_doc["last_used"].isoformat() if key_doc.get("last_used") else None,
            "is_active": key_doc.get("is_active", True),
            "notes": key_doc.get("notes", ""),
        }
    return base


@router.get("/accounts")
async def list_accounts(current_user: dict = Depends(require_staff)):
    db = get_database()
    businesses = [b async for b in db.businesses.find().sort("created_at", -1)]
    items = [await _serialize_account_with_key(db, b) for b in businesses]
    return {"businesses": items, "total": len(items)}


@router.post("/accounts")
async def create_account(data: CreateBusinessAccountRequest, current_user: dict = Depends(require_staff)):
    db = get_database()
    existing = await db.businesses.find_one({"email": data.email.lower()})
    if existing:
        raise HTTPException(status_code=400, detail="A business account with this email already exists")
    now = datetime.utcnow()
    doc = {
        "business_name": data.business_name,
        "contact_name": data.contact_name,
        "email": data.email.lower(),
        "hashed_password": get_password_hash(data.password),
        "phone": data.phone or "",
        "website": data.website or "",
        "app_url": data.app_url or "",
        "business_type": data.business_type or "",
        "monthly_volume": data.monthly_volume or "",
        "status": "active",
        "plan": "business",
        "wallet_balance": data.wallet_balance or 0,
        "total_wallet_spent": 0,
        "created_at": now,
    }
    result = await db.businesses.insert_one(doc)
    api_key = await _create_api_key_for_business(db, result.inserted_id, price_per_call=data.price_per_call or 0)
    if data.notes:
        await db.business_api_keys.update_one({"business_id": result.inserted_id}, {"$set": {"notes": data.notes}})
    return {"success": True, "message": "Business account created", "api_key": api_key}


@router.put("/accounts/{business_id}")
async def update_account(business_id: str, data: UpdateBusinessAccountRequest, current_user: dict = Depends(require_staff)):
    db = get_database()
    oid = ObjectId(business_id)
    payload = data.model_dump(exclude_unset=True)

    business_fields = {k: v for k, v in payload.items() if k not in ("price_per_call", "is_active", "notes") and v is not None}
    unset_fields = {}
    verifier = str(current_user.get("_id", current_user.get("username", "admin")))
    for field in ("email_verified", "url_verified"):
        if field in payload:
            if payload[field] is True:
                business_fields[f"{field}_by"] = verifier
                business_fields[f"{field}_at"] = datetime.utcnow()
            else:
                unset_fields[f"{field}_by"] = ""
                unset_fields[f"{field}_at"] = ""
    if business_fields or unset_fields:
        update_ops = {}
        if business_fields:
            update_ops["$set"] = business_fields
        if unset_fields:
            update_ops["$unset"] = unset_fields
        await db.businesses.update_one({"_id": oid}, update_ops)

    key_fields = {}
    if "price_per_call" in payload and payload["price_per_call"] is not None:
        key_fields["price_per_call"] = payload["price_per_call"]
    if "is_active" in payload and payload["is_active"] is not None:
        key_fields["is_active"] = payload["is_active"]
    if "notes" in payload and payload["notes"] is not None:
        key_fields["notes"] = payload["notes"]
    if key_fields:
        await db.business_api_keys.update_one({"business_id": oid}, {"$set": key_fields})

    return {"success": True, "message": "Business account updated"}


@router.post("/accounts/{business_id}/key/regenerate")
async def regenerate_key(business_id: str, current_user: dict = Depends(require_staff)):
    db = get_database()
    oid = ObjectId(business_id)
    existing = await db.business_api_keys.find_one({"business_id": oid})
    price = existing.get("price_per_call", 0) if existing else 0
    plaintext = await _create_api_key_for_business(db, oid, price_per_call=price)
    return {"success": True, "message": "API key regenerated", "api_key": plaintext}


@router.post("/accounts/{business_id}/key/revoke")
async def revoke_key(business_id: str, current_user: dict = Depends(require_staff)):
    db = get_database()
    result = await db.business_api_keys.update_one({"business_id": ObjectId(business_id)}, {"$set": {"is_active": False}})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="No API key found for this business")
    return {"success": True, "message": "API key revoked"}


@router.post("/accounts/{business_id}/key/activate")
async def activate_key(business_id: str, current_user: dict = Depends(require_staff)):
    db = get_database()
    result = await db.business_api_keys.update_one({"business_id": ObjectId(business_id)}, {"$set": {"is_active": True}})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="No API key found for this business")
    return {"success": True, "message": "API key activated"}


@router.delete("/accounts/{business_id}/key")
async def delete_key(business_id: str, current_user: dict = Depends(require_staff)):
    db = get_database()
    result = await db.business_api_keys.delete_one({"business_id": ObjectId(business_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="No API key found for this business")
    return {"success": True, "message": "API key deleted"}
