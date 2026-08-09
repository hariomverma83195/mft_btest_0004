import sys
import os
import uuid
import json
import redis
from fastapi import FastAPI, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Add parent directory to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'gradio_demo'))

app = FastAPI(title="IDM-VTON Scalable API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Connect to Redis
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0)

class JobResponse(BaseModel):
    job_id: str
    status: str
    queue_position: int

@app.post("/api/queue/tryon", response_model=JobResponse)
async def queue_tryon(
    human_image_b64: str = Form(...),
    garment_image_b64: str = Form(...),
    garment_description: str = Form(...),
    category: str = Form(default="upper_body"),
    use_auto_mask: bool = Form(default=True),
    use_auto_crop: bool = Form(default=True),
    denoise_steps: int = Form(default=30),
    seed: int = Form(default=42)
):
    """Submit a job to the queue"""
    job_id = str(uuid.uuid4())
    
    job_data = {
        "job_id": job_id,
        "human_image": human_image_b64,
        "garment_image": garment_image_b64,
        "garment_description": garment_description,
        "category": category,
        "use_auto_mask": use_auto_mask,
        "use_auto_crop": use_auto_crop,
        "denoise_steps": denoise_steps,
        "seed": seed
    }
    
    # Push to Redis Queue
    queue_len = redis_client.rpush("tryon_queue", json.dumps(job_data))
    
    # Set initial status
    redis_client.setex(f"job:{job_id}", 3600, json.dumps({"status": "queued"}))
    
    return {
        "job_id": job_id,
        "status": "queued",
        "queue_position": queue_len
    }

@app.get("/api/queue/status/{job_id}")
async def get_status(job_id: str):
    """Check job status"""
    result = redis_client.get(f"job:{job_id}")
    if not result:
        raise HTTPException(status_code=404, detail="Job not found")
    
    return json.loads(result)
