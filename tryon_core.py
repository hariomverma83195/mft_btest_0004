"""
Core Virtual Try-On Engine
Shared logic between Gradio and FastAPI implementations
"""
import sys
import os

# Add absolute paths for imports - must be before other imports
_current_file = os.path.abspath(__file__)
_current_dir = os.path.dirname(_current_file)
_parent_dir = os.path.dirname(_current_dir)
_gradio_demo_dir = os.path.join(_parent_dir, 'gradio_demo')

# Insert at beginning of path to ensure these are checked first
if _parent_dir not in sys.path:
    sys.path.insert(0, _parent_dir)
if _gradio_demo_dir not in sys.path:
    sys.path.insert(0, _gradio_demo_dir)

import torch
import gc
import numpy as np
from PIL import Image
from typing import List, Tuple, Optional, Dict
from transformers import (
    CLIPImageProcessor,
    CLIPVisionModelWithProjection,
    CLIPTextModel,
    CLIPTextModelWithProjection,
    AutoTokenizer
)
from diffusers import DDPMScheduler, AutoencoderKL
from torchvision import transforms
from torchvision.transforms.functional import to_pil_image
from detectron2.data.detection_utils import convert_PIL_to_numpy, _apply_exif_orientation

from src.tryon_pipeline import StableDiffusionXLInpaintPipeline as TryonPipeline
from src.unet_hacked_garmnet import UNet2DConditionModel as UNet2DConditionModel_ref
from src.unet_hacked_tryon import UNet2DConditionModel
from utils_mask import get_mask_location
import apply_net
from preprocess.humanparsing.run_parsing import Parsing
from preprocess.openpose.run_openpose import OpenPose

try:
    import bitsandbytes as bnb
    from accelerate.hooks import AlignDevicesHook, CpuOffload, remove_hook_from_module
    bnb_available = True
except ImportError:
    bnb_available = False


class TryOnEngine:
    """
    Core engine for virtual try-on inference.

    Supported load_mode values
    --------------------------
    'fp16'  : Full float16, no quantisation. Recommended for >=16 GB VRAM (AWS).
    'bf16'  : Full bfloat16, no quantisation. Best on A100 / H100 (TF32 + BF16).
    '8bit'  : INT8 quantisation via bitsandbytes. Needs ~10 GB VRAM.
    '4bit'  : NF4 quantisation via bitsandbytes. Works on 8 GB VRAM.
    """

    VALID_MODES = ('fp16', 'bf16', '8bit', '4bit')

    def __init__(self, load_mode: str = "fp16", enable_cpu_offload: bool = False, fixed_vae: bool = True):
        if load_mode not in self.VALID_MODES:
            raise ValueError(f"load_mode must be one of {self.VALID_MODES}, got: '{load_mode}'")

        self.load_mode = load_mode
        self.enable_cpu_offload = enable_cpu_offload
        self.fixed_vae = fixed_vae

        self.device = 'cuda:0' if torch.cuda.is_available() else 'cpu'
        self.model_id = 'yisol/IDM-VTON'
        self.vae_model_id = 'madebyollin/sdxl-vae-fp16-fix'

        # --- Resolve dtype from load_mode ---
        if load_mode == 'bf16':
            # bfloat16: better numerics than fp16, no inf overflow.
            # Native on A100 / H100; emulated (slower) on older GPUs.
            self.dtype = torch.bfloat16
        else:
            # fp16, 4bit, 8bit all operate in float16 arithmetic
            self.dtype = torch.float16

        # dtypeQuantize = dtype used when loading weights before optional quantisation
        self.dtypeQuantize = self.dtype

        # --- Validate quantisation dependencies ---
        if load_mode in ('4bit', '8bit') and not bnb_available:
            raise ImportError(
                f"bitsandbytes is required for {load_mode} quantisation. "
                "Install it with:  pip install bitsandbytes"
            )

        # --- TF32 (Tensor Float 32) ---
        # TF32 gives ~1.5x speedup on Ampere+ (A10G, A100, H100) at negligible
        # precision cost. Safe to enable in fp16/bf16 full-precision modes.
        # Disabled in quantised modes for reproducibility.
        _allow_tf32 = load_mode in ('fp16', 'bf16')
        torch.backends.cudnn.allow_tf32 = _allow_tf32
        torch.backends.cuda.allow_tf32 = _allow_tf32

        # Model components (lazy loaded)
        self.pipe = None
        self.unet = None
        self.UNet_Encoder = None
        self.need_restart_cpu_offloading = False

        # Processing models (lazy loaded)
        self.parsing_model = None
        self.openpose_model = None

    def torch_gc(self):
        """Garbage collection for CUDA memory"""
        if torch.cuda.is_available():
            with torch.cuda.device('cuda'):
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        gc.collect()
    
    def quantize_4bit(self, module):
        """Apply 4-bit quantization"""
        if not bnb_available:
            raise ImportError("bitsandbytes required for 4-bit quantization")
        
        for name, child in module.named_children():
            if isinstance(child, torch.nn.Linear):
                in_features = child.in_features
                out_features = child.out_features
                device = child.weight.data.device
                has_bias = child.bias is not None
                
                bnb_4bit_compute_dtype = torch.float16
                quant_type = "nf4"
                
                new_layer = bnb.nn.Linear4bit(
                    in_features,
                    out_features,
                    bias=has_bias,
                    compute_dtype=bnb_4bit_compute_dtype,
                    quant_type=quant_type,
                )
                new_layer.load_state_dict(child.state_dict())
                new_layer = new_layer.to(device)
                setattr(module, name, new_layer)
            else:
                self.quantize_4bit(child)
    
    def quantize_8bit(self, module):
        """Apply 8-bit quantization"""
        if not bnb_available:
            raise ImportError("bitsandbytes required for 8-bit quantization")
        
        for name, child in module.named_children():
            if isinstance(child, torch.nn.Linear):
                in_features = child.in_features
                out_features = child.out_features
                device = child.weight.data.device
                has_bias = child.bias is not None
                
                if hasattr(bnb.nn, "Linear8bitLt"):
                    new_layer = bnb.nn.Linear8bitLt(in_features, out_features, bias=has_bias)
                else:
                    raise AttributeError("bitsandbytes.nn does not have Linear8bitLt")
                
                new_layer.load_state_dict(child.state_dict())
                new_layer = new_layer.to(device)
                setattr(module, name, new_layer)
            else:
                self.quantize_8bit(child)
    
    def optionally_disable_offloading(self, pipeline):
        """Disable CPU offloading if enabled"""
        is_model_cpu_offload = False
        is_sequential_cpu_offload = False
        
        if pipeline is not None:
            for _, component in pipeline.components.items():
                if isinstance(component, torch.nn.Module) and hasattr(component, "_hf_hook"):
                    if not is_model_cpu_offload:
                        is_model_cpu_offload = isinstance(component._hf_hook, CpuOffload)
                    if not is_sequential_cpu_offload:
                        is_sequential_cpu_offload = isinstance(component._hf_hook, AlignDevicesHook)
                    remove_hook_from_module(component, recurse=True)
        
        return (is_model_cpu_offload, is_sequential_cpu_offload)
    
    def restart_cpu_offload(self):
        """Restart CPU offloading"""
        self.optionally_disable_offloading(self.pipe)
        gc.collect()
        torch.cuda.empty_cache()
        self.pipe.enable_model_cpu_offload()
        
        if hasattr(self.pipe.unet, 'encoder_hid_proj') and self.pipe.unet.encoder_hid_proj is not None:
            self.pipe.unet.encoder_hid_proj.to(self.pipe.unet.device)
    
    def load_models(self):
        """Load all models (lazy loading)"""
        if self.pipe is not None:
            return  # Already loaded

        is_quantised = self.load_mode in ('4bit', '8bit')
        print(f"Loading models in {self.load_mode} mode on {self.device}...")

        # ── UNet ──────────────────────────────────────────────────────────────
        self.unet = UNet2DConditionModel.from_pretrained(
            self.model_id,
            subfolder="unet",
            torch_dtype=self.dtypeQuantize,
        )
        if self.load_mode == '4bit' and bnb_available:
            self.quantize_4bit(self.unet)
        elif self.load_mode == '8bit' and bnb_available:
            self.quantize_8bit(self.unet)
        elif not is_quantised:
            # In fp16/bf16 mode load directly to device for faster startup
            self.unet = self.unet.to(self.device)
        self.unet.requires_grad_(False)

        # ── Tokenizers ────────────────────────────────────────────────────────
        tokenizer_one = AutoTokenizer.from_pretrained(
            self.model_id, subfolder="tokenizer", use_fast=False
        )
        tokenizer_two = AutoTokenizer.from_pretrained(
            self.model_id, subfolder="tokenizer_2", use_fast=False
        )

        # ── Noise Scheduler ───────────────────────────────────────────────────
        noise_scheduler = DDPMScheduler.from_pretrained(self.model_id, subfolder="scheduler")

        # ── Text Encoders ─────────────────────────────────────────────────────
        text_encoder_one = CLIPTextModel.from_pretrained(
            self.model_id, subfolder="text_encoder", torch_dtype=self.dtype
        )
        text_encoder_two = CLIPTextModelWithProjection.from_pretrained(
            self.model_id, subfolder="text_encoder_2", torch_dtype=self.dtype
        )

        # ── Image Encoder ─────────────────────────────────────────────────────
        image_encoder = CLIPVisionModelWithProjection.from_pretrained(
            self.model_id, subfolder="image_encoder", torch_dtype=self.dtype
        )
        if self.load_mode == '4bit' and bnb_available:
            self.quantize_4bit(image_encoder)
        elif self.load_mode == '8bit' and bnb_available:
            self.quantize_8bit(image_encoder)

        # ── VAE ───────────────────────────────────────────────────────────────
        # Always use the fp16-fixed VAE for numerical stability regardless of mode
        if self.fixed_vae:
            vae = AutoencoderKL.from_pretrained(self.vae_model_id, torch_dtype=self.dtype)
        else:
            vae = AutoencoderKL.from_pretrained(
                self.model_id, subfolder="vae", torch_dtype=self.dtype
            )

        # ── Garment UNet Encoder ──────────────────────────────────────────────
        self.UNet_Encoder = UNet2DConditionModel_ref.from_pretrained(
            self.model_id, subfolder="unet_encoder", torch_dtype=self.dtypeQuantize
        )
        if self.load_mode == '4bit' and bnb_available:
            self.quantize_4bit(self.UNet_Encoder)
        elif self.load_mode == '8bit' and bnb_available:
            self.quantize_8bit(self.UNet_Encoder)
        self.UNet_Encoder.requires_grad_(False)

        # Freeze all models
        image_encoder.requires_grad_(False)
        vae.requires_grad_(False)
        text_encoder_one.requires_grad_(False)
        text_encoder_two.requires_grad_(False)

        # ── Pipeline ──────────────────────────────────────────────────────────
        self.pipe = TryonPipeline.from_pretrained(
            self.model_id,
            unet=self.unet,
            vae=vae,
            feature_extractor=CLIPImageProcessor(),
            text_encoder=text_encoder_one,
            text_encoder_2=text_encoder_two,
            tokenizer=tokenizer_one,
            tokenizer_2=tokenizer_two,
            scheduler=noise_scheduler,
            image_encoder=image_encoder,
            torch_dtype=self.dtype,
        )
        self.pipe.unet_encoder = self.UNet_Encoder
        self.pipe.unet_encoder.to(self.device)

        if hasattr(self.pipe.unet, 'encoder_hid_proj') and self.pipe.unet.encoder_hid_proj is not None:
            self.pipe.unet.encoder_hid_proj.to(self.device)

        # Quantise text encoders only in quantised modes (in-place, after pipeline build)
        if self.load_mode == '4bit' and bnb_available:
            if self.pipe.text_encoder is not None:
                self.quantize_4bit(self.pipe.text_encoder)
            if self.pipe.text_encoder_2 is not None:
                self.quantize_4bit(self.pipe.text_encoder_2)
        elif self.load_mode == '8bit' and bnb_available:
            if self.pipe.text_encoder is not None:
                self.quantize_8bit(self.pipe.text_encoder)
            if self.pipe.text_encoder_2 is not None:
                self.quantize_8bit(self.pipe.text_encoder_2)

        print(f"✅ Models loaded successfully [{self.load_mode}, dtype={self.dtype}]")

    def load_processing_models(self):
        """Load parsing and openpose models"""
        if self.parsing_model is None:
            self.parsing_model = Parsing(0)
        if self.openpose_model is None:
            self.openpose_model = OpenPose(0)
            self.openpose_model.preprocessor.body_estimation.model.to(self.device)
    
    def pil_to_binary_mask(self, pil_image, threshold=0):
        """Convert PIL image to binary mask (vectorised)"""
        # TEAM_001: Bug fix — was O(n²) nested Python loop; now single numpy op
        np_image = np.array(pil_image.convert("L"))
        mask = (np_image > threshold).astype(np.uint8) * 255
        return Image.fromarray(mask)
    
    def generate(
        self,
        human_img: Image.Image,
        garment_img: Image.Image,
        garment_description: str,
        category: str = "upper_body",
        use_auto_mask: bool = True,
        use_auto_crop: bool = True,
        denoise_steps: int = 30,
        seed: int = 42,
        num_images: int = 1,
        randomize_seed: bool = False,
        manual_mask: Optional[Image.Image] = None,
        original_image: Optional[Image.Image] = None
    ) -> Tuple[List[Image.Image], Image.Image]:
        """
        Generate virtual try-on images
        
        Args:
            human_img: Human image (RGB PIL Image)
            garment_img: Garment image (RGB PIL Image)
            garment_description: Text description of garment
            category: Garment category (upper_body, lower_body, dresses)
            use_auto_mask: Use automatic masking
            use_auto_crop: Use auto-crop and stitching
            denoise_steps: Number of denoising steps
            seed: Random seed
            num_images: Number of images to generate
            randomize_seed: Randomize seed for each image
            manual_mask: Manual mask image (optional)
            original_image: Original full-resolution image for stitching (optional)
        
        Returns:
            Tuple of (generated_images, mask_gray_image)
        """
        # Load models if not already loaded
        self.load_models()
        self.load_processing_models()
        
        # Handle CPU offloading
        if self.need_restart_cpu_offloading and self.enable_cpu_offload:
            self.restart_cpu_offload()
        elif self.enable_cpu_offload:
            self.pipe.enable_model_cpu_offload()
            if hasattr(self.pipe.unet, 'encoder_hid_proj') and self.pipe.unet.encoder_hid_proj is not None:
                self.pipe.unet.encoder_hid_proj.to(self.pipe.unet.device)
        
        self.torch_gc()
        
        # Move pipe to device
        self.pipe.to(self.device)
        self.pipe.unet_encoder.to(self.device)
        
        if hasattr(self.pipe.unet, 'encoder_hid_proj') and self.pipe.unet.encoder_hid_proj is not None:
            self.pipe.unet.encoder_hid_proj.to(self.device)
        
        # Prepare transforms
        tensor_transform = transforms.Compose([
            transforms.ToTensor(),
            transforms.Normalize([0.5], [0.5]),
        ])
        
        # Resize garment
        garment_img = garment_img.convert("RGB").resize((768, 1024))
        human_img_orig = human_img.convert("RGB")
        
        # Handle auto-crop and stitching
        if use_auto_crop and original_image is not None:
            orig = original_image
            orig_w, orig_h = orig.size
            scale_factor = 1024 / orig_h
            final_w = int(orig_w * scale_factor)
            final_h = 1024
            final_background = orig.resize((final_w, final_h))
            
            target_width = int(min(orig_w, orig_h * (3 / 4)))
            target_height = int(min(orig_h, orig_w * (4 / 3)))
            left_orig = (orig_w - target_width) / 2
            top_orig = (orig_h - target_height) / 2
            left_final = int(left_orig * scale_factor)
            top_final = int(top_orig * scale_factor)
            crop_width_final = int(target_width * scale_factor)
            crop_height_final = int(target_height * scale_factor)
            crop_size = (crop_width_final, crop_height_final)
            
            human_img_resized = human_img_orig.resize((768, 1024))
        else:
            human_img_resized = human_img_orig.resize((768, 1024))
            final_background = None
            crop_size = None
            left_final = None
            top_final = None
        
        # Generate or use mask
        if use_auto_mask:
            keypoints = self.openpose_model(human_img_resized.resize((384, 512)))
            model_parse, _ = self.parsing_model(human_img_resized.resize((384, 512)))
            mask, mask_gray = get_mask_location('hd', category, model_parse, keypoints)
            mask = mask.resize((768, 1024))
        else:
            if manual_mask is not None:
                mask_alpha = manual_mask.convert("L").resize((768, 1024))
                mask = self.pil_to_binary_mask(mask_alpha)
            else:
                mask = Image.new('L', (768, 1024), 0)
        
        # Create mask_gray
        mask_gray = (1 - transforms.ToTensor()(mask)) * tensor_transform(human_img_resized)
        mask_gray = to_pil_image((mask_gray + 1.0) / 2.0)
        
        # Get pose image with DensePose
        # Construct absolute paths to config and model files
        # Both are in the root IDM-VTON directory
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        config_path = os.path.join(base_dir, 'configs', 'densepose_rcnn_R_50_FPN_s1x.yaml')
        model_path = os.path.join(base_dir, 'ckpt', 'densepose', 'model_final_162be9.pkl')
        
        human_img_arg = _apply_exif_orientation(human_img_resized.resize((384, 512)))
        human_img_arg = convert_PIL_to_numpy(human_img_arg, format="BGR")
        
        args_apply = apply_net.create_argument_parser().parse_args((
            'show',
            config_path,
            model_path,
            'dp_segm', '-v', '--opts', 'MODEL.DEVICE', 'cuda'
        ))
        pose_img = args_apply.func(args_apply, human_img_arg)
        pose_img = pose_img[:, :, ::-1]
        pose_img = Image.fromarray(pose_img).resize((768, 1024))
        
        # Move text encoders to device
        if self.pipe.text_encoder is not None:
            self.pipe.text_encoder.to(self.device)
        if self.pipe.text_encoder_2 is not None:
            self.pipe.text_encoder_2.to(self.device)
        
        # Generate images
        with torch.no_grad():
            with torch.cuda.amp.autocast(dtype=self.dtype):
                prompt = "model is wearing " + garment_description
                negative_prompt = "monochrome, lowres, bad anatomy, worst quality, low quality"
                
                with torch.inference_mode():
                    (
                        prompt_embeds,
                        negative_prompt_embeds,
                        pooled_prompt_embeds,
                        negative_pooled_prompt_embeds,
                    ) = self.pipe.encode_prompt(
                        prompt,
                        num_images_per_prompt=1,
                        do_classifier_free_guidance=True,
                        negative_prompt=negative_prompt,
                    )
                    
                    prompt_cloth = "a photo of " + garment_description
                    (
                        prompt_embeds_c,
                        _,
                        _,
                        _,
                    ) = self.pipe.encode_prompt(
                        prompt_cloth,
                        num_images_per_prompt=1,
                        do_classifier_free_guidance=False,
                        negative_prompt=negative_prompt,
                    )
                    
                    pose_img_tensor = tensor_transform(pose_img).unsqueeze(0).to(self.device, self.dtype)
                    garm_tensor = tensor_transform(garment_img).unsqueeze(0).to(self.device, self.dtype)
                    
                    results = []
                    current_seed = seed
                    
                    for i in range(num_images):
                        if randomize_seed:
                            current_seed = torch.randint(0, 2**32, size=(1,)).item()
                        
                        generator = torch.Generator(self.device).manual_seed(current_seed) if seed != -1 else None
                        current_seed = current_seed + i
                        
                        if hasattr(self.pipe.unet, 'encoder_hid_proj') and self.pipe.unet.encoder_hid_proj is not None:
                            self.pipe.unet.encoder_hid_proj.to(self.pipe.unet.device)
                        
                        images = self.pipe(
                            prompt_embeds=prompt_embeds.to(self.device, self.dtype),
                            negative_prompt_embeds=negative_prompt_embeds.to(self.device, self.dtype),
                            pooled_prompt_embeds=pooled_prompt_embeds.to(self.device, self.dtype),
                            negative_pooled_prompt_embeds=negative_pooled_prompt_embeds.to(self.device, self.dtype),
                            num_inference_steps=denoise_steps,
                            generator=generator,
                            strength=1.0,
                            pose_img=pose_img_tensor.to(self.device, self.dtype),
                            text_embeds_cloth=prompt_embeds_c.to(self.device, self.dtype),
                            cloth=garm_tensor.to(self.device, self.dtype),
                            mask_image=mask,
                            image=human_img_resized,
                            height=1024,
                            width=768,
                            ip_adapter_image=garment_img.resize((768, 1024)),
                            guidance_scale=2.0,
                        )[0]
                        
                        # Stitch back if auto-crop enabled
                        if use_auto_crop and final_background is not None:
                            final_img = final_background.copy()
                            gen_img = images[0].resize(crop_size)
                            final_img.paste(gen_img, (left_final, top_final))
                            results.append(final_img)
                        else:
                            results.append(images[0])
        
        return results, mask_gray
