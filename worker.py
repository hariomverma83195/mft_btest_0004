import os
import time
import json
import base64
import redis
from tryon_core import TryOnEngine
from api_utils import base64_to_image, image_to_base64, prepare_image_for_processing

# Connect to Redis
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0)

# Initialize Engine (Global)
print("Initializing GPU Worker...")
engine = TryOnEngine(load_mode="4bit", enable_cpu_offload=False, fixed_vae=True)
engine.load_models()
engine.load_processing_models()
print("GPU Worker Ready!")

def process_job(job_data):
    """Process a single try-on job"""
    try:
        job_id = job_data['job_id']
        print(f"Processing job {job_id}...")
        
        # Decode inputs
        human_img = base64_to_image(job_data['human_image'])
        garment_img = base64_to_image(job_data['garment_image'])
        
        # Prepare
        human_img = prepare_image_for_processing(human_img)
        garment_img = prepare_image_for_processing(garment_img)
        original_img = human_img.copy() if job_data.get('use_auto_crop', True) else None
        
        # Generate
        generated_images, masked_image = engine.generate(
            human_img=human_img,
            garment_img=garment_img,
            garment_description=job_data['garment_description'],
            category=job_data['category'],
            use_auto_mask=job_data['use_auto_mask'],
            use_auto_crop=job_data['use_auto_crop'],
            denoise_steps=job_data['denoise_steps'],
            seed=job_data['seed'],
            num_images=1,
            randomize_seed=False,
            original_image=original_img
        )
        
        # Encode results
        result = {
            "status": "completed",
            "generated_image": image_to_base64(generated_images[0]),
            "masked_image": image_to_base64(masked_image)
        }
        
        # Save result to Redis (expire in 1 hour)
        redis_client.setex(f"job:{job_id}", 3600, json.dumps(result))
        print(f"Job {job_id} completed!")
        
    except Exception as e:
        print(f"Job {job_id} failed: {str(e)}")
        error_result = {"status": "failed", "error": str(e)}
        redis_client.setex(f"job:{job_id}", 3600, json.dumps(error_result))

def start_worker():
    """Main worker loop"""
    print("Worker listening for jobs...")
    while True:
        # Pop job from queue (blocking)
        # 'tryon_queue' is the list name
        _, job_json = redis_client.blpop("tryon_queue")
        job_data = json.loads(job_json)
        process_job(job_data)

if __name__ == "__main__":
    start_worker()
