from typing import Dict, List, Any
from PIL import Image
import io
import base64
import torch
from transformers import AutoImageProcessor, Swin2SRForImageSuperResolution

class EndpointHandler:
    def __init__(self, path=""):
        # Load model from the local path (where you uploaded the weights)
        print(f"Loading Model from {path}...")
        self.processor = AutoImageProcessor.from_pretrained(path)
        self.model = Swin2SRForImageSuperResolution.from_pretrained(path)
        print("Model Loaded!")

    def __call__(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Args:
            data (:obj:):
                includes the input data and the parameters for the inference.
        """
        # 1. Get input image (base64)
        inputs = data.pop("inputs", data)
        image_b64 = inputs.get("image")
        
        # 2. Decode
        image = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
        
        # 3. Process
        inputs = self.processor(image, return_tensors="pt")
        
        # 4. Inference
        with torch.no_grad():
            outputs = self.model(**inputs)
        
        # 5. Post-process
        output = outputs.reconstruction.data.squeeze().float().cpu().clamp_(0, 1).numpy()
        output = np.moveaxis(output, 0, -1)
        output = (output * 255.0).round().astype(np.uint8)
        output_image = Image.fromarray(output)
        
        # 6. Encode result
        buffered = io.BytesIO()
        output_image.save(buffered, format="PNG")
        img_str = base64.b64encode(buffered.getvalue()).decode()
        
        return [{"generated_image": img_str}]
