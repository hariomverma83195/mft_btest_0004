from datetime import datetime, timedelta
from typing import Optional
from jose import JWTError, jwt
import bcrypt
from fastapi import Depends, HTTPException, status, Request, Header
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.security.utils import get_authorization_scheme_param
import os
from dotenv import load_dotenv

from models.user import TokenData, UserInDB
from database import get_database

# Load environment variables
load_dotenv()

# JWT settings
SECRET_KEY = os.getenv("SECRET_KEY", "your-secret-key-change-this-in-production")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))

# OAuth2 scheme for bearer tokens
security = HTTPBearer()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash"""
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))


def get_password_hash(password: str) -> str:
    """Hash a password"""
    # Bcrypt has a 72-byte limit, truncate to be safe
    password_bytes = password.encode('utf-8')[:72]
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password_bytes, salt)
    return hashed.decode('utf-8')


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Create JWT access token"""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    
    to_encode.update({"exp": expire, "type": "access"})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def create_refresh_token(data: dict) -> str:
    """Create JWT refresh token"""
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "type": "refresh"})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
) -> dict:
    """
    Dependency to get current user from JWT token
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    
    try:
        token = credentials.credentials
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        
        # Check token type
        if payload.get("type") != "access":
            raise credentials_exception
        
        username: str = payload.get("sub")
        user_id: str = payload.get("user_id")
        
        if username is None or user_id is None:
            raise credentials_exception
        
        token_data = TokenData(username=username, user_id=user_id)
        
    except JWTError:
        raise credentials_exception
    
    # Special case for hardcoded admin
    if token_data.username == "mohak@gmail.com":
        return {
            "_id": "admin_id",
            "username": "mohak@gmail.com",
            "email": "mohak@gmail.com",
            "role": "superadmin",
            "plan": "enterprise",
            "is_active": True,
            "created_at": datetime.utcnow()
        }

    # Get user from database
    db = get_database()
    user = await db.users.find_one({"username": token_data.username})
    
    if user is None:
        raise credentials_exception
    
    if not user.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user"
        )
    
    # Store user in request state for rate limiting
    request.state.user = user

    return user


# ─── Platform API Key auth ───────────────────────────────────────────────────
# A completely separate, optional dependency for the /api/tryon* endpoints.
# Accepts EITHER:
#   Authorization: Bearer <JWT>   (existing user login flow — unchanged)
#   X-API-Key: vton_pk_xxxxx      (standalone platform key for B2B clients)

security_optional = HTTPBearer(auto_error=False)


async def get_current_user_or_platform_key(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_optional),
    x_api_key: Optional[str] = Header(None),
) -> dict:
    """
    Dual-auth dependency.
    1. If Authorization: Bearer <token> is present → validate as JWT (existing flow)
    2. If X-API-Key: vton_pk_xxx is present → validate as a standalone platform key
    3. Neither → 401
    """
    # ── Path 1: JWT Bearer token (existing user account system) ──────────────
    if credentials and credentials.credentials:
        try:
            token = credentials.credentials
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            if payload.get("type") != "access":
                raise HTTPException(status_code=401, detail="Invalid token type")

            username: str = payload.get("sub")
            user_id: str = payload.get("user_id")
            if not username or not user_id:
                raise HTTPException(status_code=401, detail="Invalid token payload")

            if username == "mohak@gmail.com":
                return {
                    "_id": "admin_id",
                    "username": "mohak@gmail.com",
                    "email": "mohak@gmail.com",
                    "role": "superadmin",
                    "plan": "enterprise",
                    "is_active": True,
                    "auth_method": "jwt",
                    "created_at": datetime.utcnow()
                }

            db = get_database()
            user = await db.users.find_one({"username": username})
            if not user:
                raise HTTPException(status_code=401, detail="User not found")
            if not user.get("is_active", True):
                raise HTTPException(status_code=403, detail="Inactive user")

            user["auth_method"] = "jwt"
            request.state.user = user
            return user

        except JWTError:
            raise HTTPException(status_code=401, detail="Invalid JWT token")

    # ── Path 2: Standalone platform API key ───────────────────────────────────
    if x_api_key and x_api_key.startswith("vton_pk_"):
        from routers.platform_keys import validate_platform_key
        key_doc = await validate_platform_key(x_api_key)

        if key_doc is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid, inactive, or quota-exceeded platform API key",
            )

        # Return a synthetic "user" so the rest of the endpoint code works unchanged
        return {
            "_id": str(key_doc["_id"]),
            "username": key_doc.get("name", "API Client"),
            "email": f"api_key_{str(key_doc['_id'])}@platform.internal",
            "role": "user",
            "plan": "pro",          # platform keys get pro-tier limits
            "is_active": True,
            "auth_method": "platform_key",
            "platform_key_id": str(key_doc["_id"]),
            "platform_key_name": key_doc.get("name", ""),
        }

    # ── Path 3: Business API key (wallet-billed, per-generation) ─────────────
    if x_api_key and x_api_key.startswith("vton_bk_"):
        import hashlib as _hashlib

        db = get_database()
        key_hash = _hashlib.sha256(x_api_key.encode()).hexdigest()
        key_doc = await db.business_api_keys.find_one({"key_hash": key_hash})
        if not key_doc or not key_doc.get("is_active", False):
            raise HTTPException(status_code=401, detail="Invalid or inactive business API key")

        business = await db.businesses.find_one({"_id": key_doc["business_id"]})
        if not business:
            raise HTTPException(status_code=401, detail="Invalid business API key")
        if business.get("status") == "suspended":
            raise HTTPException(status_code=403, detail="This business account has been suspended")

        monthly_limit = key_doc.get("monthly_limit")
        if monthly_limit and key_doc.get("used_this_month", 0) >= monthly_limit:
            raise HTTPException(status_code=429, detail="Monthly generation limit reached for this API key")

        price_per_call = key_doc.get("price_per_call", 0) or 0
        if price_per_call > 0 and business.get("wallet_balance", 0) < price_per_call:
            raise HTTPException(status_code=402, detail="Insufficient wallet balance. Please top up to continue.")

        return {
            "_id": str(business["_id"]),
            "username": business.get("business_name", "Business"),
            "email": business.get("email", f"business_{str(business['_id'])}@platform.internal"),
            "role": "business",
            "plan": "business",
            "is_active": True,
            "auth_method": "business_key",
            "business_id": str(business["_id"]),
            "business_key_id": str(key_doc["_id"]),
            "price_per_call": price_per_call,
        }

    raise HTTPException(
        status_code=401,
        detail="Authentication required. Provide 'Authorization: Bearer <token>' or 'X-API-Key: vton_pk_xxx / vton_bk_xxx' header.",
    )


async def verify_refresh_token(token: str) -> Optional[dict]:
    """Verify refresh token and return payload"""

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        
        # Check token type
        if payload.get("type") != "refresh":
            return None
        
        return payload
    except JWTError:
        return None


# --- OTP Functions ---

import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import pyotp

def generate_otp(secret: str = None) -> str:
    """Generate a 6-digit TOTP (Time-based OTP)"""
    if not secret:
        # Generate a random base32 secret
        secret = pyotp.random_base32()
    
    # We create a TOTP object and generate the current OTP
    totp = pyotp.TOTP(secret, interval=300) # Valid for 5 minutes
    return totp.now(), secret

def verify_otp_code(secret: str, otp: str) -> bool:
    """Verify the provided OTP against the user's secret"""
    totp = pyotp.TOTP(secret, interval=300)
    return totp.verify(otp)

def send_otp_email(to_email: str, otp: str, subject: str = "Your IDM-VTON Verification Code"):
    """
    Send OTP email using SMTP.
    If no SMTP config is present, mock it by printing to console.
    """
    # Force reload env vars in case they changed
    load_dotenv(override=True)
    
    smtp_server = os.getenv("SMTP_SERVER")
    smtp_port = os.getenv("SMTP_PORT")
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    
    # Strip whitespace from credentials if they exist
    if smtp_user: smtp_user = smtp_user.strip()
    if smtp_password: smtp_password = smtp_password.strip()
    if smtp_server: smtp_server = smtp_server.strip()
    
    if not all([smtp_server, smtp_port, smtp_user, smtp_password]):
        print(f"\n[MOCK EMAIL] To: {to_email}")
        print(f"[MOCK EMAIL] OTP: {otp}\n")
        return True
        
    try:
        msg = MIMEMultipart()
        msg['From'] = os.getenv("SMTP_FROM", smtp_user)
        msg['To'] = to_email
        msg['Subject'] = subject
        
        body = f"""
        <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2 style="color: #6366f1;">IDM-VTON Verification</h2>
                <p>Hello,</p>
                <p>Your verification code is:</p>
                <h1 style="background: #f3f4f6; padding: 10px; border-radius: 8px; display: inline-block; letter-spacing: 5px;">{otp}</h1>
                <p>This code will expire in 5 minutes.</p>
                <p>If you didn't request this, please ignore this email.</p>
            </body>
        </html>
        """
        
        msg.attach(MIMEText(body, 'html'))
        
        server = smtplib.SMTP(smtp_server, int(smtp_port))
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)
        server.quit()
        return True
    except Exception as e:
        print(f"Failed to send email: {e}")
        # Build resilience: verify locally if email fails in dev
        print(f"[FALLBACK] OTP for {to_email}: {otp}")
        return False
