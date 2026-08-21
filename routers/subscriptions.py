"""
Image-pack subscriptions — one-time Razorpay purchases that bump a user's
plan tier. Mirrors the wallet top-up pattern in routers/businesses.py, but
for regular user accounts (JWT auth) instead of businesses.
"""
import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from auth import get_current_user
from database import get_database
from custom_rate_limit import PLAN_LIMITS

router = APIRouter(prefix="/api/subscriptions", tags=["Subscriptions"])


# ─── Plan catalog (single source of truth — matches the frontend's
#     fallbackPlans in src/app/upgrade/page.tsx) ────────────────────────────

PLANS = {
    "images_500": {
        "id": "images_500",
        "name": "Starter Pack",
        "price": 1250,
        "amount": 125000,
        "images": 500,
        "description": "For creators testing regular virtual try-ons.",
        "upgrade_plan": "pro",
    },
    "images_1000": {
        "id": "images_1000",
        "name": "Growth Pack",
        "price": 2000,
        "amount": 200000,
        "images": 1000,
        "description": "Best value for frequent generation and styling.",
        "popular": True,
        "upgrade_plan": "pro",
    },
    "images_3000": {
        "id": "images_3000",
        "name": "Studio Pack",
        "price": 5000,
        "amount": 500000,
        "images": 3000,
        "description": "High-volume package for heavy personal usage.",
        "upgrade_plan": "enterprise",
    },
}


def _public_plan(plan: dict) -> dict:
    return {k: v for k, v in plan.items() if k != "upgrade_plan"}


class CreateOrderRequest(BaseModel):
    plan_id: str


class VerifyPaymentRequest(BaseModel):
    plan_id: str
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


@router.get("/plans")
async def list_plans():
    return {"plans": [_public_plan(p) for p in PLANS.values()]}


@router.post("/create-order")
async def create_order(data: CreateOrderRequest, current_user: dict = Depends(get_current_user)):
    plan = PLANS.get(data.plan_id)
    if not plan:
        raise HTTPException(status_code=400, detail="Unknown plan_id")

    key_id = os.getenv("RAZORPAY_KEY_ID")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        raise HTTPException(
            status_code=503,
            detail="Payment gateway not configured on this server (set RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET)",
        )

    import razorpay
    client = razorpay.Client(auth=(key_id, key_secret))
    order = client.order.create({
        "amount": plan["amount"],
        "currency": "INR",
        "notes": {"user_id": str(current_user["_id"]), "plan_id": plan["id"]},
    })

    return {
        "order_id": order["id"],
        "amount": plan["amount"],
        "currency": "INR",
        "key_id": key_id,
        "plan": _public_plan(plan),
    }


@router.post("/verify-payment")
async def verify_payment(data: VerifyPaymentRequest, current_user: dict = Depends(get_current_user)):
    plan = PLANS.get(data.plan_id)
    if not plan:
        raise HTTPException(status_code=400, detail="Unknown plan_id")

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
    new_plan = plan["upgrade_plan"]
    old_plan = current_user.get("plan", "free")

    update_fields = {"plan": new_plan}
    push_ops = {}
    if new_plan != old_plan:
        push_ops["plan_history"] = {
            "from_plan": old_plan,
            "to_plan": new_plan,
            "changed_at": datetime.utcnow(),
            "changed_by": f"subscription:{plan['id']}",
        }

    update_op = {"$set": update_fields}
    if push_ops:
        update_op["$push"] = push_ops

    await db.users.update_one({"_id": current_user["_id"]}, update_op)

    daily_limit = current_user.get("daily_limit") or PLAN_LIMITS.get(new_plan, PLAN_LIMITS["free"])

    return {
        "success": True,
        "message": f"Subscription activated: {plan['images']} images added.",
        "plan": new_plan,
        "image_limit": plan["images"],
        "daily_limit": daily_limit,
    }
