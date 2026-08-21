"""
Public and general pricing endpoints for MEFIT virtual try-on platform.
Provides consumer plans, business volume tiers, calculator models, and quote requests.
"""
import os
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, EmailStr

from database import get_database

router = APIRouter(prefix="/api/pricing", tags=["Pricing"])

# ── Catalog Data ─────────────────────────────────────────────────────────────

CONSUMER_PLANS = [
    {
        "id": "free",
        "name": "Free",
        "eyebrow": "START FREE",
        "price": 0,
        "price_formatted": "₹0",
        "billing_period": "month",
        "price_suffix": "/ month",
        "generations": 10,
        "detail": ["10 generations per month", "No card required"],
        "features": [
            "Garment try-on",
            "Standard queue",
            "1 concurrent job",
            "7-day history",
            "Watermarked output",
        ],
        "popular": False,
        "cta": "Start Free",
    },
    {
        "id": "standard",
        "name": "Standard",
        "eyebrow": "MOST POPULAR",
        "price": 1999,
        "price_formatted": "₹1,999",
        "billing_period": "month",
        "price_suffix": "/ month",
        "generations": 500,
        "detail": ["500 generations per month", "₹4.00 per generation"],
        "features": [
            "Garment try-on",
            "Standard queue",
            "1 concurrent job",
            "30-day history",
            "HD, no watermark",
            "Commercial use",
        ],
        "popular": True,
        "cta": "Choose Standard",
    },
    {
        "id": "pro",
        "name": "Pro",
        "eyebrow": "BEST FOR VOLUME",
        "price": 3999,
        "price_formatted": "₹3,999",
        "billing_period": "month",
        "price_suffix": "/ month",
        "generations": 1000,
        "detail": ["1,000 generations per month", "2× capacity • ₹4.00 unit rate"],
        "features": [
            "Everything in Standard",
            "Priority queue",
            "5 concurrent jobs",
            "180-day history",
            "Batch queue up to 25",
            "Priority support",
        ],
        "popular": False,
        "cta": "Choose Pro",
    },
]

CONSUMER_YEARLY_PLANS = [
    {
        "id": "free_yearly",
        "name": "Free",
        "eyebrow": "ALWAYS FREE",
        "price": 0,
        "price_formatted": "₹0",
        "billing_period": "year",
        "price_suffix": "",
        "generations": 10,
        "detail": ["10 generations per month", "No annual payment"],
        "features": [
            "Garment try-on",
            "Standard queue",
            "1 concurrent job",
            "7-day history",
            "Watermarked output",
            "Monthly reset",
        ],
        "popular": False,
        "cta": "Start Free",
    },
    {
        "id": "standard_yearly",
        "name": "Standard Yearly",
        "eyebrow": "MOST POPULAR • SAVE 10%",
        "price": 21588,
        "price_formatted": "₹1,799",
        "billing_period": "year",
        "price_suffix": "/ month",
        "generations": 500,
        "detail": ["500 generations per month", "₹21,588 billed yearly (Save 10%)"],
        "features": [
            "Save 10% or ₹2,400 per year",
            "Garment try-on",
            "Standard queue",
            "1 concurrent job",
            "30-day history",
            "HD, no watermark",
            "Commercial use",
            "Annual-term rollover",
        ],
        "popular": True,
        "cta": "Get Standard Yearly",
    },
    {
        "id": "pro_yearly",
        "name": "Pro Yearly",
        "eyebrow": "SAVE 12.5% • 200 BONUS",
        "price": 41988,
        "price_formatted": "₹3,499",
        "billing_period": "year",
        "price_suffix": "/ month",
        "generations": 1200,
        "detail": ["1,000 + 200 bonus per month", "₹41,988 billed yearly (Save 12.5%)"],
        "features": [
            "Save 12.5% or ₹6,000 per year",
            "Garment try-on",
            "Priority queue",
            "5 concurrent jobs",
            "180-day history",
            "HD, no watermark",
            "Batch queue up to 25",
            "Priority support",
            "Annual-term rollover",
        ],
        "popular": False,
        "cta": "Get Pro Yearly",
    },
]

BUSINESS_TIERS = [
    {
        "id": "starter_payg",
        "name": "Pay As You Go",
        "badge": "FLEXIBLE",
        "min_volume": 1,
        "max_volume": 500,
        "price_per_call": 5.00,
        "price_formatted": "₹5.00",
        "unit": "per generation",
        "description": "Ideal for startups and growing brands integrating virtual fitting room.",
        "features": [
            "REST API & synchronous base64 try-on",
            "Standard queue processing",
            "Embeddable widget integration",
            "Real-time analytics dashboard",
            "Standard email support",
            "No monthly commitment or expiry",
        ],
        "popular": False,
    },
    {
        "id": "growth",
        "name": "Growth Tier",
        "badge": "POPULAR",
        "min_volume": 501,
        "max_volume": 2500,
        "price_per_call": 3.50,
        "price_formatted": "₹3.50",
        "unit": "per generation",
        "description": "For high-traffic e-commerce stores with active shopper try-on engagement.",
        "features": [
            "30% discount on per-generation rate",
            "Priority GPU queue (< 5s latency)",
            "Webhooks & batch generation API",
            "Shopify / WooCommerce native sync",
            "99.5% uptime SLA",
            "Priority technical support & Slack channel",
        ],
        "popular": True,
    },
    {
        "id": "scale",
        "name": "Scale Tier",
        "badge": "HIGH VOLUME",
        "min_volume": 2501,
        "max_volume": 10000,
        "price_per_call": 2.50,
        "price_formatted": "₹2.50",
        "unit": "per generation",
        "description": "For established fashion retailers and marketplaces with massive catalog volumes.",
        "features": [
            "50% discount on base per-generation rate",
            "Dedicated inference pipeline",
            "Custom model fine-tuning for garment categories",
            "Multi-account & sub-client access management",
            "99.9% uptime SLA guarantee",
            "Dedicated account manager & 24/7 incident response",
        ],
        "popular": False,
    },
    {
        "id": "enterprise",
        "name": "Enterprise Custom",
        "badge": "CUSTOM",
        "min_volume": 10000,
        "max_volume": None,
        "price_per_call": 1.75,
        "price_formatted": "From ₹1.75",
        "unit": "volume negotiated",
        "description": "Tailored for global retail giants, apparel platforms, and white-label partners.",
        "features": [
            "Lowest per-call volume pricing (< ₹2.00)",
            "Dedicated private GPU cluster (on-prem or VPC)",
            "Custom pose generation & 3D body fitting models",
            "Full white-label widget with custom branding",
            "Custom enterprise security & SOC2 compliance docs",
            "Dedicated engineering integration squad",
        ],
        "popular": False,
    },
]

WALLET_BONUS_TIERS = [
    {"min_amount": 5000, "bonus_percent": 5, "bonus_label": "+5% Extra Credit"},
    {"min_amount": 20000, "bonus_percent": 10, "bonus_label": "+10% Extra Credit"},
    {"min_amount": 50000, "bonus_percent": 15, "bonus_label": "+15% Extra Credit"},
]

FEATURE_COMPARISON = [
    {"feature": "Garment Try-On AI", "free": "Included", "standard": "Included", "pro": "Included", "business": "Included (REST + SDK)"},
    {"feature": "Monthly Generations", "free": "10", "standard": "500", "pro": "1,000", "business": "Pay-as-you-go / Unlimited"},
    {"feature": "Image Quality", "free": "Standard", "standard": "HD", "pro": "HD (Lossless)", "business": "Full HD / 4K Options"},
    {"feature": "Watermark", "free": "Yes", "standard": "No", "pro": "No", "business": "No Watermark"},
    {"feature": "Commercial License", "free": "No", "standard": "Yes", "pro": "Yes", "business": "Full Commercial & Resale"},
    {"feature": "API Access", "free": "No", "standard": "No", "pro": "Standard", "business": "High-Throughput API Key"},
    {"feature": "Queue Priority", "free": "Standard", "standard": "Standard", "pro": "Priority", "business": "Dedicated / High Priority"},
    {"feature": "Batch Processing", "free": "No", "standard": "No", "pro": "Up to 25", "business": "Unlimited Async Queue"},
    {"feature": "Support Level", "free": "Community", "standard": "Email", "pro": "Priority Email", "business": "Dedicated Rep & SLA"},
]

FAQS = [
    {
        "q": "How does the business pricing model work?",
        "a": "Business accounts operate on a flexible wallet top-up model. You load balance via Razorpay or bank transfer, and each API call automatically deducts your account's negotiated rate per generation. There are no surprise overage fees.",
    },
    {
        "q": "Can I get discounted rates for high volume?",
        "a": "Yes! We offer automatic volume tiers: starting from ₹5.00/call down to ₹1.75/call or lower for enterprise volumes exceeding 10,000+ generations monthly.",
    },
    {
        "q": "Do wallet credits expire?",
        "a": "No, your prepaid wallet balance never expires. You can generate whenever your customers shop.",
    },
    {
        "q": "How is Virtual Try-On billed for consumer vs business accounts?",
        "a": "Consumers can buy monthly subscriptions or fixed image packs for personal styling on mefit.in. Businesses receive API keys, SDK integration widgets, and per-call wallet billing for their websites/apps.",
    },
    {
        "q": "What payment methods are supported?",
        "a": "We accept all major credit/debit cards, UPI (Google Pay, PhonePe, Paytm), Net Banking via Razorpay, as well as wire transfer / corporate invoicing for enterprise contracts.",
    },
]


# ── Pydantic Request Models ──────────────────────────────────────────────────

class QuoteRequest(BaseModel):
    name: str
    email: EmailStr
    company: str
    monthly_volume: str
    use_case: Optional[str] = ""
    phone: Optional[str] = ""
    notes: Optional[str] = ""


# ── Public Endpoints ─────────────────────────────────────────────────────────

@router.get("")
@router.get("/")
async def get_full_pricing():
    """Returns complete pricing details for consumer plans, business tiers, and feature matrix."""
    return {
        "currency": "INR",
        "currency_symbol": "₹",
        "consumer": {
            "monthly": CONSUMER_PLANS,
            "yearly": CONSUMER_YEARLY_PLANS,
        },
        "business": {
            "tiers": BUSINESS_TIERS,
            "wallet_bonuses": WALLET_BONUS_TIERS,
            "base_rate": 5.00,
        },
        "feature_matrix": FEATURE_COMPARISON,
        "faqs": FAQS,
    }


@router.get("/business")
async def get_business_pricing():
    """Returns business-specific pricing, volume tiers, and wallet bonus thresholds."""
    return {
        "currency": "INR",
        "currency_symbol": "₹",
        "base_rate_per_call": 5.00,
        "tiers": BUSINESS_TIERS,
        "wallet_bonuses": WALLET_BONUS_TIERS,
        "billing_model": "prepaid_wallet",
        "calculator": {
            "tiers": [
                {"up_to": 500, "rate": 5.00},
                {"up_to": 2500, "rate": 3.50},
                {"up_to": 10000, "rate": 2.50},
                {"up_to": 999999, "rate": 1.75},
            ]
        }
    }


@router.post("/quote")
async def submit_quote_request(data: QuoteRequest):
    """Submits an enterprise custom pricing quote request."""
    db = get_database()
    now = datetime.utcnow()
    doc = data.model_dump()
    doc.update({
        "type": "pricing_quote",
        "status": "new",
        "created_at": now,
        "updated_at": now,
    })
    result = await db.business_leads.insert_one(doc)
    return {
        "success": True,
        "id": str(result.inserted_id),
        "message": "Thank you! Our enterprise solutions team will contact you within 24 business hours.",
    }
