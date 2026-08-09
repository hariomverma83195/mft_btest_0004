"""
ComfyUI-based Virtual Try-On Engine (Qwen Image Edit)

Uploads garment + person images to a remote ComfyUI server, submits the
Qwen Image Edit workflow, polls for completion, and downloads the result.

Flow:
    1. Upload garment + person images to ComfyUI /upload/image
    2. Clone the embedded API-format workflow, inject filenames + prompt + seed
    3. POST to /prompt
    4. Poll /history/{prompt_id} until done
    5. GET /view to download the SaveImage output
"""
import os
import json
import time
import uuid
import copy
import random
import requests
from PIL import Image
from io import BytesIO
from typing import List, Tuple, Optional

import logging

logger = logging.getLogger("comfyui_engine")

# ─── Default prompt ──────────────────────────────────────────────────────────
DEFAULT_TRYON_PROMPT = (
    "Take only the clothing from the first image and put it on the person in the second image. Keep the person's face, hair, skin, body, pose, and background from the second image exactly the same. Only change their clothes."
)

# ─── Load Qwen workflow from JSON file ───────────────────────────────────────
# We load qwen_new_wf_api.json directly so the workflow always matches ComfyUI.
#
_WORKFLOW_JSON_PATH = os.path.join(
    os.path.dirname(__file__), "..", "qwen_new_wf_api.json"
)

def _load_workflow() -> dict:
    path = os.path.abspath(_WORKFLOW_JSON_PATH)
    if not os.path.exists(path):
        raise FileNotFoundError(f"Workflow JSON not found: {path}")
    with open(path, "r") as f:
        wf = json.load(f)
    return wf

QWEN_WORKFLOW = _load_workflow()
logger.info(f"Loaded workflow from {os.path.abspath(_WORKFLOW_JSON_PATH)} — nodes: {list(QWEN_WORKFLOW.keys())}")

# ─── Node IDs (configurable via env for flexibility) ─────────────────────────
NODE_GARMENT_IMAGE = os.environ.get("NODE_GARMENT_IMAGE", "78")
NODE_PERSON_IMAGE = os.environ.get("NODE_PERSON_IMAGE", "164")
NODE_KSAMPLER_EXTRACT = os.environ.get("NODE_KSAMPLER_EXTRACT", "3")
NODE_KSAMPLER_TRANSFER = os.environ.get("NODE_KSAMPLER_TRANSFER", "180")




class ComfyUITryOnEngine:
    """
    Virtual try-on engine that delegates inference to a remote ComfyUI server
    running the Qwen Image Edit workflow.

    The FastAPI/Celery side does NO GPU work — it only:
    1. Uploads images via HTTP
    2. Submits the workflow
    3. Polls for results
    4. Downloads the output image
    """

    def __init__(
        self,
        comfyui_url: str = None,
        timeout: int = None,
        workflow: dict = None,
    ):
        self.comfyui_url = (
            comfyui_url
            or os.environ.get("COMFYUI_URL", "http://localhost:8188")
        ).rstrip("/")
        self.timeout = timeout or int(os.environ.get("COMFYUI_TIMEOUT", "600"))
        self.client_id = str(uuid.uuid4())
        self._workflow = workflow or QWEN_WORKFLOW

        logger.info(f"ComfyUI engine configured: {self.comfyui_url}")

    # ── Health check ─────────────────────────────────────────────────────────

    def check_connection(self) -> dict:
        """Check if ComfyUI server is reachable. Returns system stats or error."""
        try:
            resp = requests.get(f"{self.comfyui_url}/system_stats", timeout=5)
            resp.raise_for_status()
            stats = resp.json()
            logger.info(f"✅ Connected to ComfyUI at {self.comfyui_url}")
            return {"connected": True, "stats": stats}
        except requests.RequestException as e:
            logger.warning(f"⚠️ ComfyUI not reachable at {self.comfyui_url}: {e}")
            return {"connected": False, "error": str(e)}

    # ── Upload ───────────────────────────────────────────────────────────────

    def _upload_image(self, image: Image.Image, filename: str) -> str:
        """Upload a PIL image to ComfyUI's input folder. Returns the server filename."""
        buf = BytesIO()
        image.save(buf, format="PNG")
        buf.seek(0)

        resp = requests.post(
            f"{self.comfyui_url}/upload/image",
            files={"image": (filename, buf, "image/png")},
            data={"subfolder": "", "type": "input", "overwrite": "true"},
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json().get("name", filename)

    # ── Build & submit ───────────────────────────────────────────────────────

    def _build_prompt(
        self,
        garment_filename: str,
        person_filename: str,
        seed: int = -1,
    ) -> dict:
        """Clone workflow and inject image filenames and seed (Prompt comes strictly from JSON)."""
        wf = copy.deepcopy(self._workflow)

        # Node 7 = Person image (Image1 in prompt = base canvas to edit)
        if NODE_PERSON_IMAGE in wf:
            wf[NODE_PERSON_IMAGE]["inputs"]["image"] = person_filename

        # Node 8 = Garment image (Image2 in prompt = reference clothing)
        if NODE_GARMENT_IMAGE in wf:
            wf[NODE_GARMENT_IMAGE]["inputs"]["image"] = garment_filename

        # Seed: only override if explicitly requested, else keep JSON defaults
        if seed >= 0:
            if NODE_KSAMPLER_EXTRACT in wf:
                wf[NODE_KSAMPLER_EXTRACT]["inputs"]["seed"] = seed
            if NODE_KSAMPLER_TRANSFER in wf:
                wf[NODE_KSAMPLER_TRANSFER]["inputs"]["seed"] = seed

        return wf

    def _submit(self, api_prompt: dict) -> str:
        """Submit workflow to ComfyUI and return the prompt_id."""
        payload = {"prompt": api_prompt, "client_id": self.client_id}
        resp = requests.post(
            f"{self.comfyui_url}/prompt", json=payload, timeout=30
        )
        resp.raise_for_status()
        data = resp.json()

        if "error" in data:
            raise RuntimeError(f"ComfyUI rejected workflow: {data['error']}")

        return data["prompt_id"]

    # ── Poll & download ──────────────────────────────────────────────────────

    def _poll(self, prompt_id: str) -> List[Image.Image]:
        """Poll /history until the entire workflow is done, then download from node 34."""
        start = time.time()
        while time.time() - start < self.timeout:
            try:
                resp = requests.get(
                    f"{self.comfyui_url}/history/{prompt_id}", timeout=10
                )
                resp.raise_for_status()
                history = resp.json()

                if prompt_id in history:
                    entry = history[prompt_id]
                    status = entry.get("status", {})
                    status_str = status.get("status_str", "")

                    # Error — abort immediately
                    if status_str == "error":
                        messages = status.get("messages", [])
                        raise RuntimeError(f"ComfyUI workflow error: {messages}")

                    # Still running — wait for ALL nodes to finish
                    # ComfyUI fills outputs incrementally, so we must wait for
                    # "success" not just any outputs (otherwise we get the first-pass
                    # VAEDecode from node 5 instead of the DetailDaemon result from node 34)
                    if status_str != "success":
                        time.sleep(2)
                        continue

                    # Entire workflow complete — download from final SaveImage node
                    outputs = entry.get("outputs", {})
                    logger.info(f"[poll] Workflow complete. Output nodes: {list(outputs.keys())}")

                    TARGET_NODE = "181"  # SaveImage from final transfer stage
                    images = []

                    if TARGET_NODE in outputs and "images" in outputs[TARGET_NODE]:
                        logger.info(f"[poll] Downloading from SaveImage node {TARGET_NODE}")
                        for img_info in outputs[TARGET_NODE]["images"]:
                            downloaded = self._download(
                                img_info["filename"],
                                img_info.get("subfolder", ""),
                                img_info.get("type", "output"),
                            )
                            images.append(downloaded)
                    else:
                        # Fallback: prefer node 60 (Stage 1 save), then node 182
                        logger.warning(f"[poll] Node {TARGET_NODE} not in outputs {list(outputs.keys())}, falling back")
                        for preferred in ["60", "182", "8"]:
                            if preferred in outputs and "images" in outputs[preferred]:
                                logger.info(f"[poll] Downloading from fallback node {preferred}")
                                for img_info in outputs[preferred]["images"]:
                                    downloaded = self._download(
                                        img_info["filename"],
                                        img_info.get("subfolder", ""),
                                        img_info.get("type", "output"),
                                    )
                                    images.append(downloaded)
                                break

                    if images:
                        return images

                    raise RuntimeError("Workflow succeeded but produced no images")

            except requests.RequestException:
                pass  # ComfyUI busy, retry

            time.sleep(2)

        raise TimeoutError(f"Job {prompt_id} timed out after {self.timeout}s")


    def _download(self, filename: str, subfolder: str, img_type: str) -> Image.Image:
        """Download a single image from ComfyUI /view endpoint."""
        resp = requests.get(
            f"{self.comfyui_url}/view",
            params={"filename": filename, "subfolder": subfolder, "type": img_type},
            timeout=30,
        )
        resp.raise_for_status()
        return Image.open(BytesIO(resp.content)).convert("RGB")

    # ── Public API ───────────────────────────────────────────────────────────

    def generate(
        self,
        human_img: Image.Image,
        garment_img: Image.Image,
        garment_description: str = "",
        prompt: Optional[str] = None,
        seed: int = -1,
        **kwargs,
    ) -> Tuple[List[Image.Image], float]:
        """
        Run virtual try-on via ComfyUI.

        Args:
            human_img:           Person photo (PIL Image, RGB)
            garment_img:         Garment product photo (PIL Image, RGB)
            garment_description: Text description (incorporated into prompt)
            prompt:              Full override prompt (if None, uses default)
            seed:                Random seed (-1 for random)

        Returns:
            (list_of_result_images, processing_time_seconds)
        """
        start_time = time.time()

        # Randomise seed each call so results never repeat
        actual_seed = seed if seed >= 0 else random.randint(0, 2**32 - 1)

        job_id = uuid.uuid4().hex[:8]
        garment_fn = f"garment_{job_id}.png"
        person_fn = f"person_{job_id}.png"

        logger.info(f"[VTON:{job_id}] Uploading images to ComfyUI...")
        self._upload_image(garment_img.convert("RGB"), garment_fn)
        self._upload_image(human_img.convert("RGB"), person_fn)

        logger.info(f"[VTON:{job_id}] Submitting workflow...")
        api_prompt = self._build_prompt(garment_fn, person_fn, actual_seed)
        prompt_id = self._submit(api_prompt)

        logger.info(f"[VTON:{job_id}] Waiting for result (prompt_id={prompt_id})...")
        result_images = self._poll(prompt_id)

        processing_time = time.time() - start_time
        logger.info(f"[VTON:{job_id}] Done in {processing_time:.1f}s — {len(result_images)} image(s)")

        return result_images, processing_time
