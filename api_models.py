"""
Pydantic models for FastAPI request/response validation
"""
from pydantic import BaseModel, Field
from typing import Optional, List


class TryOnResponse(BaseModel):
    """Response model for virtual try-on"""
    success: bool = Field(..., description="Whether the operation was successful")
    generated_images: List[str] = Field(..., description="Generated images (base64 or file paths)")
    message: Optional[str] = Field(None, description="Additional message or error details")
    processing_time: Optional[float] = Field(None, description="Processing time in seconds")

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "generated_images": ["data:image/png;base64,iVBORw0KGgoAAAANS..."],
                "message": "Generated 1 image successfully",
                "processing_time": 12.5,
            }
        }


class HealthResponse(BaseModel):
    """Response model for health check"""
    status: str = Field(..., description="Service status (healthy / degraded)")
    comfyui_connected: bool = Field(..., description="Whether ComfyUI server is reachable")
    comfyui_url: str = Field(..., description="ComfyUI server URL")

    class Config:
        json_schema_extra = {
            "example": {
                "status": "healthy",
                "comfyui_connected": True,
                "comfyui_url": "http://79.116.201.103:51145",
            }
        }


class ErrorResponse(BaseModel):
    """Response model for errors"""
    success: bool = Field(default=False, description="Always False for errors")
    error: str = Field(..., description="Error message")
    detail: Optional[str] = Field(None, description="Detailed error information")

    class Config:
        json_schema_extra = {
            "example": {
                "success": False,
                "error": "Invalid image format",
                "detail": "The uploaded file is not a valid image",
            }
        }
