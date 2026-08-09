"""
Pydantic models for User authentication
"""
from pydantic import BaseModel, EmailStr, Field, validator
from typing import Optional
from datetime import datetime
import re


class UserCreate(BaseModel):
    """Model for user registration — no password, OTP is the only factor"""
    username: str = Field(..., min_length=3, max_length=50)
    email: EmailStr
    
    @validator('username')
    def validate_username(cls, v):
        """Validate username format"""
        if not re.match(r'^[a-zA-Z0-9_-]+$', v):
            raise ValueError('Username can only contain letters, numbers, hyphens, and underscores')
        return v


class UserLogin(BaseModel):
    """Model for login — accepts username or email, OTP sent to registered email"""
    username_or_email: str


class VerifyOTP(BaseModel):
    """Model for OTP verification"""
    username: str
    otp: str


class UserResponse(BaseModel):
    """Model for user response (without password)"""
    id: str
    username: str
    email: str
    created_at: datetime
    is_active: bool
    plan: str = "free"
    role: str = "user"  # Added role field for admin access
    usage_count: int = 0
    
    class Config:
        from_attributes = True


class UserInDB(BaseModel):
    """Model for user in database"""
    id: Optional[str] = None
    username: str
    email: str
    hashed_password: str
    created_at: datetime
    is_active: bool = True
    plan: str = "free"
    usage_count: int = 0
    api_key: Optional[str] = None
    otp: Optional[str] = None
    otp_expiry: Optional[datetime] = None


class Token(BaseModel):
    """Model for JWT token response"""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class TokenData(BaseModel):
    """Model for token payload data"""
    username: Optional[str] = None
    user_id: Optional[str] = None
