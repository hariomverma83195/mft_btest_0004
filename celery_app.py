"""
Celery application and task definitions for ComfyUI-based virtual try-on.
The worker process sends jobs to a remote ComfyUI server via HTTP — no GPU needed.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from celery import Celery
from celery.utils.log import get_task_logger

logger = get_task_logger(__name__)

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery(
    "idm_vton",
    broker=REDIS_URL,
    backend=REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_expires=3600,           # Results expire after 1 hour
    worker_concurrency=2,          # Can run multiple since we're just doing HTTP calls
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
)


# Lazy-loaded engine (one instance per worker process)
_engine = None


def _get_engine():
    """Get or initialise the ComfyUI engine (cached per worker process)."""
    global _engine
    if _engine is None:
        from tryon_comfyui import ComfyUITryOnEngine
        logger.info("Initialising ComfyUITryOnEngine...")
        _engine = ComfyUITryOnEngine()
        status = _engine.check_connection()
        if status["connected"]:
            logger.info("✅ ComfyUI connection verified")
        else:
            logger.warning(f"⚠️ ComfyUI not reachable: {status.get('error')}")
    return _engine


@celery_app.task(bind=True, name="tryon_task", max_retries=1)
def run_tryon_task(self, job_params: dict) -> dict:
    """
    Virtual try-on task. Sends images to a remote ComfyUI server — no local GPU needed.

    job_params keys:
        human_image_b64:      Base64-encoded person image
        garment_image_b64:    Base64-encoded garment image
        garment_description:  Text description of the garment
        seed:                 Random seed (-1 for random)

    Returns:
        {"generated_images": [base64_str, ...], "processing_time": float}
    """
    import base64 as b64
    from io import BytesIO
    from PIL import Image

    logger.info(f"Starting task {self.request.id}")

    engine = _get_engine()

    # Decode images from base64
    def _b64_to_pil(b64_str: str) -> Image.Image:
        if "," in b64_str:
            b64_str = b64_str.split(",")[1]
        return Image.open(BytesIO(b64.b64decode(b64_str))).convert("RGB")

    human_img = _b64_to_pil(job_params["human_image_b64"])
    garment_img = _b64_to_pil(job_params["garment_image_b64"])

    # Run inference via ComfyUI
    generated_images, processing_time = engine.generate(
        human_img=human_img,
        garment_img=garment_img,
        garment_description=job_params.get("garment_description", ""),
        seed=job_params.get("seed", -1),
    )

    # Encode results to base64
    def _pil_to_b64(img: Image.Image) -> str:
        buf = BytesIO()
        img.save(buf, format="PNG")
        return f"data:image/png;base64,{b64.b64encode(buf.getvalue()).decode()}"

    result_images = [_pil_to_b64(img) for img in generated_images]

    logger.info(f"Task {self.request.id} done in {processing_time:.1f}s")

    return {
        "generated_images": result_images,
        "processing_time": processing_time,
    }
