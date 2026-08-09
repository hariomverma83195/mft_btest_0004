"""
Utility functions for FastAPI image handling
"""
import base64
import io
import os
from PIL import Image
from typing import Union, Optional
import datetime


def image_to_base64(image: Image.Image, format: str = "PNG") -> str:
    """
    Convert PIL Image to base64 string
    
    Args:
        image: PIL Image
        format: Image format (PNG, JPEG, etc.)
    
    Returns:
        Base64 encoded string with data URI prefix
    """
    buffered = io.BytesIO()
    image.save(buffered, format=format)
    img_str = base64.b64encode(buffered.getvalue()).decode()
    return f"data:image/{format.lower()};base64,{img_str}"


def base64_to_image(base64_string: str) -> Image.Image:
    """
    Convert base64 string to PIL Image
    
    Args:
        base64_string: Base64 encoded image string (with or without data URI prefix)
    
    Returns:
        PIL Image
    """
    # Remove data URI prefix if present
    if ',' in base64_string:
        base64_string = base64_string.split(',')[1]
    
    image_data = base64.b64decode(base64_string)
    image = Image.open(io.BytesIO(image_data))
    return image


def bytes_to_image(image_bytes: bytes) -> Image.Image:
    """
    Convert bytes to PIL Image
    
    Args:
        image_bytes: Image bytes
    
    Returns:
        PIL Image
    """
    return Image.open(io.BytesIO(image_bytes))


def save_image_to_file(
    image: Image.Image,
    output_dir: str = "outputs",
    base_filename: str = "tryon",
    seed: Optional[int] = None
) -> str:
    """
    Save PIL Image to file
    
    Args:
        image: PIL Image
        output_dir: Output directory
        base_filename: Base filename
        seed: Optional seed to include in filename
    
    Returns:
        File path
    """
    os.makedirs(output_dir, exist_ok=True)
    
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    seed_str = f"_seed{seed}" if seed is not None else ""
    filename = f"{base_filename}_{timestamp}{seed_str}.png"
    filepath = os.path.join(output_dir, filename)
    
    # Handle duplicate filenames
    counter = 1
    while os.path.exists(filepath):
        filename = f"{base_filename}_{timestamp}_{counter}{seed_str}.png"
        filepath = os.path.join(output_dir, filename)
        counter += 1
    
    image.save(filepath)
    return filepath


def validate_image(image: Image.Image, max_size: tuple = (4096, 4096)) -> tuple[bool, Optional[str], Image.Image]:
    """
    Validate image dimensions and format. Auto-resizes if too large.
    
    Args:
        image: PIL Image
        max_size: Maximum allowed dimensions (width, height)
    
    Returns:
        Tuple of (is_valid, error_message, image)
        The image may be resized if it exceeded max_size.
    """
    # Auto-resize if dimensions exceed maximum
    if image.width > max_size[0] or image.height > max_size[1]:
        image = image.copy()
        image.thumbnail(max_size, Image.LANCZOS)
    
    if image.mode not in ['RGB', 'RGBA', 'L']:
        return False, f"Unsupported image mode: {image.mode}", image
    
    return True, None, image

# ── Human detection & NSFW detection ──────────────────────────────────────────
_detector = None
_nsfw_detector = None

def is_nsfw_present(image: Image.Image, threshold: float = 0.50) -> bool:
    """
    Detects if the image contains NSFW content using Falconsai/nsfw_image_detection.
    """
    global _nsfw_detector
    if _nsfw_detector is None:
        from transformers import pipeline
        _nsfw_detector = pipeline("image-classification", model="Falconsai/nsfw_image_detection", device=-1)

    if image.mode != "RGB":
        image = image.convert("RGB")

    results = _nsfw_detector(image)
    # Output is like: [{'label': 'normal', 'score': 0.9}, {'label': 'nsfw', 'score': 0.1}]
    for r in results:
        if r["label"] == "nsfw" and r["score"] > threshold:
            return True
    return False


def is_human_present(image: Image.Image) -> bool:
    """
    Detects if a person is present using facebook/detr-resnet-50.
    Model is pre-cached on disk — no download happens at request time.
    """
    global _detector
    if _detector is None:
        from transformers import pipeline
        _detector = pipeline("object-detection", model="facebook/detr-resnet-50", device=-1)

    if image.mode != "RGB":
        image = image.convert("RGB")

    results = _detector(image)
    for r in results:
        if r["label"] == "person" and r["score"] > 0.60:
            return True
    return False


def prepare_image_for_processing(image: Image.Image) -> Image.Image:
    """
    Prepare image for processing (convert to RGB, etc.)
    
    Args:
        image: PIL Image
    
    Returns:
        Processed PIL Image
    """
    # Convert to RGB if needed
    if image.mode != 'RGB':
        image = image.convert('RGB')
    
    return image
