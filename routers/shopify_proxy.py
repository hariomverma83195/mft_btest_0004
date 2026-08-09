# TEAM_004: Shopify Proxy Router for FastAPI
# These endpoints handle requests coming through Shopify's App Proxy.
# App Proxy requests are forwarded from the storefront via:
#   https://shop.myshopify.com/apps/vton/tryon → https://backend/shopify/tryon
#
# Unlike the regular /api/tryon endpoints, these do NOT require JWT auth.
# Instead, they verify the HMAC signature that Shopify attaches to proxy requests.

import hmac
import hashlib
import os
import uuid
import time
import base64
import io
import logging
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, File, Form, UploadFile, HTTPException, Request, Query
from fastapi.responses import JSONResponse
from PIL import Image

logger = logging.getLogger("shopify_proxy")

router = APIRouter(prefix="/shopify", tags=["shopify"])

SHOPIFY_CLIENT_SECRET = os.getenv("SHOPIFY_CLIENT_SECRET", "")

# ─── HMAC Signature Verification ───────────────────────────────────────────────
# TEAM_004: Shopify signs all App Proxy requests with an HMAC.
# We verify this to ensure the request genuinely came from Shopify.

def verify_shopify_proxy_signature(query_params: dict) -> bool:
    """
    Verify the HMAC signature on a Shopify App Proxy request.
    Shopify sends a 'signature' query parameter computed from all other params.
    """
    if not SHOPIFY_CLIENT_SECRET:
        logger.warning("SHOPIFY_CLIENT_SECRET not configured — skipping verification")
        return True  # Allow in dev mode when secret isn't set

    signature = query_params.get("signature", "")
    if not signature:
        return False

    # Build the message: sort all params except 'signature', then join as key=value
    filtered = {k: v for k, v in query_params.items() if k != "signature"}
    sorted_params = sorted(filtered.items())
    message = "&".join(f"{k}={v}" for k, v in sorted_params)

    # Compute HMAC-SHA256
    computed = hmac.new(
        SHOPIFY_CLIENT_SECRET.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(computed, signature)


# ─── Proxy Endpoints ──────────────────────────────────────────────────────────

@router.post("/tryon")
async def shopify_tryon(
    request: Request,
    human_image: UploadFile = File(...),
    garment_image: UploadFile = File(...),
    garment_description: str = Form("clothing item"),
    category: str = Form("upper_body"),
):
    """
    Submit a try-on job via Shopify App Proxy.
    This is the storefront-facing endpoint — no JWT, uses proxy signature.
    """
    # Verify Shopify proxy signature (GET params are on the URL even for POST)
    query_params = dict(request.query_params)
    if not verify_shopify_proxy_signature(query_params):
        raise HTTPException(status_code=403, detail="Invalid Shopify proxy signature")

    # Validate category
    valid_categories = ["upper_body", "lower_body", "dresses"]
    if category not in valid_categories:
        category = "upper_body"

    try:
        # Read images
        human_bytes = await human_image.read()
        garment_bytes = await garment_image.read()

        # Validate images
        try:
            Image.open(io.BytesIO(human_bytes)).verify()
            Image.open(io.BytesIO(garment_bytes)).verify()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid image file(s)")

        # Generate job ID
        job_id = f"shopify_{uuid.uuid4().hex[:12]}"

        # Import and dispatch Celery task
        from celery_app import run_tryon_task

        # Encode images as base64 for Celery (must be JSON-serialisable)
        human_b64 = base64.b64encode(human_bytes).decode("utf-8")
        garment_b64 = base64.b64encode(garment_bytes).decode("utf-8")

        job_params = {
            "human_image_b64": human_b64,
            "garment_image_b64": garment_b64,
            "garment_description": garment_description,
            "seed": -1,
        }

        run_tryon_task.apply_async(
            args=[job_params],
            task_id=job_id,
        )

        logger.info(f"Shopify try-on job submitted: {job_id}")

        return JSONResponse({
            "job_id": job_id,
            "status": "pending",
            "message": "Try-on job submitted successfully",
        })

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error submitting shopify try-on: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/jobs/{job_id}")
async def shopify_job_status(
    request: Request,
    job_id: str,
):
    """
    Poll for try-on job results via Shopify App Proxy.
    Returns the job status and, if complete, the generated images.
    """
    # Verify Shopify proxy signature
    query_params = dict(request.query_params)
    if not verify_shopify_proxy_signature(query_params):
        raise HTTPException(status_code=403, detail="Invalid Shopify proxy signature")

    try:
        from celery_app import celery_app

        result = celery_app.AsyncResult(job_id)

        if result.state == "PENDING":
            return JSONResponse({
                "status": "pending",
                "job_id": job_id,
            })
        elif result.state == "STARTED":
            return JSONResponse({
                "status": "processing",
                "job_id": job_id,
            })
        elif result.state == "SUCCESS":
            data = result.result
            return JSONResponse({
                "status": "success",
                "job_id": job_id,
                "generated_images": data.get("generated_images", []),
                "processing_time": data.get("processing_time"),
            })
        elif result.state == "FAILURE":
            return JSONResponse({
                "status": "failure",
                "job_id": job_id,
                "error": str(result.result),
            })
        else:
            return JSONResponse({
                "status": result.state.lower(),
                "job_id": job_id,
            })

    except Exception as e:
        logger.error(f"Error polling shopify job {job_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/health")
async def shopify_health():
    """Health check endpoint for the Shopify integration."""
    return JSONResponse({
        "status": "ok",
        "service": "vton-shopify-proxy",
        "timestamp": time.time(),
    })
