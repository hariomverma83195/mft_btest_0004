"""
FastAPI Server for Virtual Try-On (ComfyUI / Qwen Image Edit backend)
Run with: uvicorn api_server:app --reload --host 0.0.0.0 --port 8000
"""
import sys
import os
import asyncio
import time
import traceback
from functools import partial
from typing import Optional, List

from fastapi import FastAPI, File, UploadFile, Form, HTTPException, Depends, Request, Header
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

from tryon_comfyui import ComfyUITryOnEngine
from api_models import TryOnResponse, HealthResponse
from api_utils import (
    image_to_base64,
    base64_to_image,
    bytes_to_image,
    validate_image,
    prepare_image_for_processing,
)
from rate_limit import limiter, RATE_LIMITS, get_user_rate_limit
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler
from celery_app import celery_app, run_tryon_task
from database import connect_to_mongo, close_mongo_connection
from routers import auth
from auth import get_current_user, get_current_user_or_platform_key

# Initialize FastAPI app
app = FastAPI(
    title="IDM-VTON API",
    description="Virtual Try-On API powered by ComfyUI + Qwen Image Edit",
    version="2.0.0",
)

# Add rate limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# CORS origins from env. Defaults to "*" (any origin) because the embeddable
# widget (routers/widget.py) is meant to run on arbitrary third-party fashion
# e-commerce sites we don't control in advance. Auth is header-based (JWT /
# X-API-Key), not cookies, so this doesn't expose session cookies cross-site.
# Set CORS_ORIGINS to a comma-separated allowlist to restrict it instead.
_raw_cors_origins = os.getenv("CORS_ORIGINS", "*")
CORS_ORIGINS: List[str] = [o.strip() for o in _raw_cors_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ComfyUI engine (lazy loaded)
_comfyui_engine: Optional[ComfyUITryOnEngine] = None

def get_engine() -> ComfyUITryOnEngine:
    """Get or initialise the ComfyUI engine (lazy, singleton)."""
    global _comfyui_engine
    if _comfyui_engine is None:
        print("Initialising ComfyUI TryOn Engine...")
        _comfyui_engine = ComfyUITryOnEngine()
        status = _comfyui_engine.check_connection()
        if status["connected"]:
            print("✅ ComfyUI connection verified")
        else:
            print(f"⚠️  ComfyUI not reachable: {status.get('error')}")
    return _comfyui_engine


@app.on_event("startup")
async def startup_event():
    """Initialise database on startup."""
    print("Starting Virtual Try-On API Server (ComfyUI backend)...")
    await connect_to_mongo()
    # Pre-check ComfyUI connection
    get_engine()


@app.on_event("shutdown")
async def shutdown_event():
    """Close database connection on shutdown."""
    await close_mongo_connection()


# Include routers
app.include_router(auth.router)

from routers import admin
app.include_router(admin.router)

from routers import permissions_router
app.include_router(permissions_router.router)

from routers import api_keys
app.include_router(api_keys.router)

from routers import shopify_proxy
app.include_router(shopify_proxy.router)

from routers import widget
app.include_router(widget.router)

from routers import platform_keys
app.include_router(platform_keys.router)

from routers import businesses
app.include_router(businesses.router)

from routers import business_leads_admin
app.include_router(business_leads_admin.router)

from routers import analytics
app.include_router(analytics.router)

from routers import subscriptions
app.include_router(subscriptions.router)

from routers import feedback
app.include_router(feedback.router)

from routers import pricing
app.include_router(pricing.router)




# ─── Health Check ────────────────────────────────────────────────────────────

@app.get("/api/health", response_model=HealthResponse, tags=["Health"])
@limiter.limit(RATE_LIMITS["health"])
async def health_check(request: Request):
    """Health check endpoint — reports ComfyUI connection status."""
    engine = get_engine()
    comfyui_status = engine.check_connection()

    return HealthResponse(
        status="healthy" if comfyui_status["connected"] else "degraded",
        comfyui_connected=comfyui_status["connected"],
        comfyui_url=engine.comfyui_url,
    )


# ─── Rate Limit Test ────────────────────────────────────────────────────────

@app.get("/api/test-rate-limit", tags=["Testing"])
async def test_rate_limit(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """Test endpoint to check rate limiting without uploading images."""
    user_plan = current_user.get("plan", "free")
    rate_limit_str = get_user_rate_limit(user_plan)

    return {
        "success": True,
        "message": "Rate limit check passed!",
        "user": current_user.get("username"),
        "plan": user_plan,
        "rate_limit": rate_limit_str,
        "usage_count": current_user.get("usage_count", 0),
    }


# ─── Try-On (async via Celery) ──────────────────────────────────────────────

@app.post("/api/tryon", tags=["Try-On"])
async def virtual_tryon(
    request: Request,
    current_user: dict = Depends(get_current_user_or_platform_key),
    human_image: UploadFile = File(..., description="Person photo"),
    garment_image: UploadFile = File(..., description="Garment product photo"),
    garment_description: str = Form(
        default="clothing item",
        description="Text description of the garment (e.g. 'blue denim jacket')",
    ),
    seed: int = Form(default=-1, ge=-1, description="Random seed (-1 for random)"),
    x_customer_id: Optional[str] = Header(None),
):
    """
    Submit a virtual try-on job. Returns a job_id immediately.
    Poll GET /api/jobs/{job_id} for results.
    """
    from custom_rate_limit import check_and_increment_quota
    from database import get_database
    import base64 as b64

    db = get_database()
    user_id = current_user["_id"]
    username = current_user.get("username")
    user_plan = current_user.get("plan", "free")
    ip_address = request.client.host
    is_business_key = current_user.get("auth_method") == "business_key"

    if not is_business_key:
        # Business keys are gated by wallet balance / monthly_limit in the auth
        # dependency itself, not the per-user daily quota system.
        await check_and_increment_quota(
            db, user_id=user_id, username=username,
            ip_address=ip_address, plan=user_plan,
        )

    # Read & validate images
    human_bytes = await human_image.read()
    garment_bytes = await garment_image.read()

    try:
        human_img = bytes_to_image(human_bytes)
        garment_img = bytes_to_image(garment_bytes)
        ok, msg, human_img = validate_image(human_img)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Invalid human image: {msg}")
            
        from api_utils import is_human_present, is_nsfw_present
        if is_nsfw_present(human_img):
            raise HTTPException(
                status_code=400,
                detail="Upload rejected: Your image was flagged for inappropriate or NSFW content. Please upload a safe image."
            )
        if not is_human_present(human_img):
            raise HTTPException(
                status_code=400, 
                detail="Sorry, we couldn't detect a person in your photo. Please upload a clear full-body human image for the Try-On."
            )
            
        ok, msg, garment_img = validate_image(garment_img)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Invalid garment image: {msg}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid image: {e}")

    # Re-encode (may have been resized by validate_image)
    import io as _io

    def _img_to_bytes(img):
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    human_bytes = _img_to_bytes(human_img)
    garment_bytes = _img_to_bytes(garment_img)

    job_params = {
        "human_image_b64": b64.b64encode(human_bytes).decode(),
        "garment_image_b64": b64.b64encode(garment_bytes).decode(),
        "garment_description": garment_description,
        "seed": seed,
    }

    task = run_tryon_task.delay(job_params)

    # Log to MongoDB
    from datetime import datetime
    log_entry = {
        "user_id": user_id,
        "username": username,
        "timestamp": datetime.utcnow(),
        "endpoint": "/api/tryon",
        "garment_description": garment_description,
        "job_id": task.id,
        "auth_method": current_user.get("auth_method", "jwt"),
    }
    if is_business_key:
        log_entry["business_id"] = current_user["business_id"]
        log_entry["customer_id"] = x_customer_id or "unknown"
        log_entry["price_per_call"] = current_user.get("price_per_call", 0)
    elif current_user.get("auth_method") == "platform_key":
        log_entry["platform_key_id"] = current_user["platform_key_id"]
        log_entry["customer_id"] = x_customer_id or "unknown"
    await db.usage_logs.insert_one(log_entry)

    # Track platform API key usage (standalone B2B keys)
    if current_user.get("auth_method") == "platform_key":
        from routers.platform_keys import record_platform_key_usage
        await record_platform_key_usage(current_user["platform_key_id"], success=True)

    # Track business API key usage — deducts wallet balance immediately at
    # submission time, matching how the per-user daily quota is also
    # incremented at submission rather than completion.
    if is_business_key:
        from bson import ObjectId as _ObjectId
        from routers.businesses import record_business_key_usage
        await record_business_key_usage(
            _ObjectId(current_user["business_id"]),
            _ObjectId(current_user["business_key_id"]),
            current_user.get("price_per_call", 0),
        )

    return JSONResponse({
        "job_id": task.id,
        "status": "queued",
        "message": "Job submitted. Poll GET /api/jobs/{job_id} for results.",
    })



# ─── Job Status Polling ─────────────────────────────────────────────────────

@app.get("/api/jobs/{job_id}", tags=["Try-On"])
async def get_job_status(job_id: str, current_user: dict = Depends(get_current_user_or_platform_key)):
    """
    Poll for try-on job results.
    Returns status: queued | started | success | failure
    """
    task = celery_app.AsyncResult(job_id)
    state = task.state

    if state == "PENDING":
        return {"job_id": job_id, "status": "queued"}
    elif state == "STARTED":
        return {"job_id": job_id, "status": "started"}
    elif state == "SUCCESS":
        result = task.result
        return {
            "job_id": job_id,
            "status": "success",
            "generated_images": result["generated_images"],
            "processing_time": result["processing_time"],
        }
    elif state == "FAILURE":
        return {"job_id": job_id, "status": "failure", "error": str(task.result)}
    else:
        return {"job_id": job_id, "status": state.lower()}


# ─── Try-On (synchronous, base64) ───────────────────────────────────────────

@app.post("/api/tryon/base64", response_model=TryOnResponse, tags=["Try-On"])
async def virtual_tryon_base64(
    request: Request,
    current_user: dict = Depends(get_current_user_or_platform_key),
    human_image_b64: str = Form(..., description="Person photo as base64 string"),
    garment_image_b64: str = Form(..., description="Garment photo as base64 string"),
    garment_description: str = Form(
        default="clothing item",
        description="Text description of the garment",
    ),
    seed: int = Form(default=-1, ge=-1, description="Random seed (-1 for random)"),
    x_customer_id: Optional[str] = Header(None),
):
    """
    Synchronous try-on endpoint with base64 images.
    Calls ComfyUI directly and waits for the result.
    """
    from custom_rate_limit import check_and_increment_quota
    from database import get_database

    db = get_database()
    user_id = current_user["_id"]
    username = current_user.get("username")
    user_plan = current_user.get("plan", "free")
    ip_address = request.client.host
    is_business_key = current_user.get("auth_method") == "business_key"

    if not is_business_key:
        await check_and_increment_quota(
            db, user_id=user_id, username=username,
            ip_address=ip_address, plan=user_plan,
        )

    try:
        # Decode images
        try:
            human_img = base64_to_image(human_image_b64)
            garment_img = base64_to_image(garment_image_b64)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid base64 image: {str(e)}")

        # Validate
        ok, msg, human_img = validate_image(human_img)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Invalid human image: {msg}")
            
        from api_utils import is_human_present, is_nsfw_present
        if is_nsfw_present(human_img):
            raise HTTPException(
                status_code=400,
                detail="Upload rejected: Your image was flagged for inappropriate or NSFW content. Please upload a safe image."
            )
        if not is_human_present(human_img):
            raise HTTPException(
                status_code=400, 
                detail="Sorry, we couldn't detect a person in your photo. Please upload a clear full-body human image for the Try-On."
            )
            
        ok, msg, garment_img = validate_image(garment_img)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Invalid garment image: {msg}")

        # Prepare
        human_img = prepare_image_for_processing(human_img)
        garment_img = prepare_image_for_processing(garment_img)

        # Call ComfyUI (runs in thread pool since it's blocking HTTP)
        engine = get_engine()
        loop = asyncio.get_event_loop()
        generated_images, processing_time = await loop.run_in_executor(
            None,
            partial(
                engine.generate,
                human_img=human_img,
                garment_img=garment_img,
                garment_description=garment_description,
                seed=seed,
            ),
        )

        result_images = [image_to_base64(img) for img in generated_images]

        # Log usage
        from datetime import datetime
        log_entry = {
            "user_id": user_id,
            "username": username,
            "timestamp": datetime.utcnow(),
            "endpoint": "/api/tryon/base64",
            "garment_description": garment_description,
            "auth_method": current_user.get("auth_method", "jwt"),
        }
        if is_business_key:
            log_entry["business_id"] = current_user["business_id"]
            log_entry["customer_id"] = x_customer_id or "unknown"
            log_entry["price_per_call"] = current_user.get("price_per_call", 0)
        elif current_user.get("auth_method") == "platform_key":
            log_entry["platform_key_id"] = current_user["platform_key_id"]
            log_entry["customer_id"] = x_customer_id or "unknown"
        await db.usage_logs.insert_one(log_entry)

        if is_business_key:
            from bson import ObjectId as _ObjectId
            from routers.businesses import record_business_key_usage
            await record_business_key_usage(
                _ObjectId(current_user["business_id"]),
                _ObjectId(current_user["business_key_id"]),
                current_user.get("price_per_call", 0),
            )

        return TryOnResponse(
            success=True,
            generated_images=result_images,
            message=f"Generated {len(generated_images)} image(s) successfully",
            processing_time=processing_time,
        )

    except HTTPException:
        raise
    except Exception as e:
        error_detail = traceback.format_exc()
        print(f"Error in virtual_tryon_base64: {error_detail}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")



if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
