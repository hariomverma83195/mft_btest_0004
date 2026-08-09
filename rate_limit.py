"""
Rate Limiting Configuration for FastAPI

TEAM_001: Daily limits are imported from custom_rate_limit.PLAN_LIMITS so
          both the SlowAPI layer and the DB-quota layer always agree.
"""
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from fastapi import Request

# Import canonical plan limits from the DB-backed quota module
from custom_rate_limit import PLAN_LIMITS, IP_LIMIT


def get_user_id_or_ip(request: Request) -> str:
    """Get user ID from request state, or fall back to IP address"""
    if hasattr(request.state, 'user') and request.state.user:
        user_id = str(request.state.user.get('_id', ''))
        if user_id:
            return f"user:{user_id}"
    return f"ip:{request.client.host}"


# Create limiter instance with user-based rate limiting
limiter = Limiter(key_func=get_user_id_or_ip)

# Rate limit configurations — derived from PLAN_LIMITS to stay in sync
RATE_LIMITS = {
    "health": "30/minute",
    "tryon_free": f"{PLAN_LIMITS['free']}/day",
    "tryon_pro": f"{PLAN_LIMITS['pro']}/day",
    "tryon_enterprise": f"{PLAN_LIMITS['enterprise']}/day",
    "default": "10/minute"
}


def get_user_rate_limit(user_plan: str) -> str:
    """Get SlowAPI rate-limit string based on user plan"""
    if user_plan == "pro":
        return RATE_LIMITS["tryon_pro"]
    elif user_plan == "enterprise":
        return RATE_LIMITS["tryon_enterprise"]
    else:  # free or unknown
        return RATE_LIMITS["tryon_free"]
