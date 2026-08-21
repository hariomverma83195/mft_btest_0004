"""
Permission-based Access Control System
Defines all available permissions and provides checking mechanisms
"""
from typing import List, Set
from fastapi import HTTPException, Depends
from auth import get_current_user
from database import get_database

# Define all available permissions in the system
AVAILABLE_PERMISSIONS = {
    # User Management
    "users:view_all": "View all users (staff + clients)",
    "users:view_clients": "View client users only",
    "users:create": "Create new users",
    "users:edit": "Edit user details",
    "users:delete": "Delete users",
    "users:change_role": "Change user roles",
    
    # Role Management  
    "roles:view": "View roles and permissions",
    "roles:create": "Create custom roles",
    "roles:edit": "Edit role permissions",
    "roles:delete": "Delete custom roles",
    
    # Try-On Operations
    "tryon:execute": "Execute virtual try-on",
    "tryon:view_history": "View try-on history",
    
    # System Settings
    "settings:view": "View system settings",
    "settings:edit": "Edit system settings",
    
    # Analytics
    "analytics:view": "View analytics dashboard",
    "analytics:export": "Export analytics data",
    
    # Quota Management
    "quota:view": "View user quotas",
    "quota:edit": "Edit user quotas",
    "quota:reset": "Reset user quotas",
}

# Default permissions for system roles (cannot be edited)
SYSTEM_ROLE_PERMISSIONS = {
    "superadmin": list(AVAILABLE_PERMISSIONS.keys()),  # All permissions
    "admin": list(AVAILABLE_PERMISSIONS.keys()),  # Same as superadmin — require_staff already treats them equally
    "manager": [
        "users:view_clients",
        "users:create",
        "users:edit",
        "quota:view",
        "quota:edit",
        "quota:reset",
        "analytics:view",
    ],
    "client": [
        # Basic permissions for regular users who sign up
        "tryon:execute",
        "tryon:view_history",
    ],
}


async def get_user_permissions(user: dict) -> Set[str]:
    """
    Get all permissions for a user based on their role
    """
    role = user.get("role", "user")
    
    # Check if it's a system role
    if role in SYSTEM_ROLE_PERMISSIONS:
        return set(SYSTEM_ROLE_PERMISSIONS[role])
    
    # Check custom role from database
    db = get_database()
    custom_role = await db.roles.find_one({"name": role})
    
    if custom_role:
        return set(custom_role.get("permissions", []))
    
    # Default: no permissions for unknown roles
    return set()


async def check_permission(
    required_permission: str,
    current_user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency to check if user has a specific permission
    Usage: Depends(check_permission("users:create"))
    """
    user_permissions = await get_user_permissions(current_user)
    
    if required_permission not in user_permissions:
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied. Required: {required_permission}"
        )
    
    return current_user


def require_permission(permission: str):
    """
    Factory function to create permission checker dependencies
    Usage: Depends(require_permission("users:create"))
    """
    async def permission_checker(current_user: dict = Depends(get_current_user)) -> dict:
        user_permissions = await get_user_permissions(current_user)
        
        if permission not in user_permissions:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied. Required: {permission}"
            )
        
        return current_user
    
    return permission_checker


async def check_any_permission(
    required_permissions: List[str],
    current_user: dict = Depends(get_current_user)
) -> dict:
    """
    Check if user has ANY of the required permissions
    """
    user_permissions = await get_user_permissions(current_user)
    
    if not any(perm in user_permissions for perm in required_permissions):
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied. Required one of: {', '.join(required_permissions)}"
        )
    
    return current_user


async def check_all_permissions(
    required_permissions: List[str],
    current_user: dict = Depends(get_current_user)
) -> dict:
    """
    Check if user has ALL of the required permissions
    """
    user_permissions = await get_user_permissions(current_user)
    
    missing_permissions = [perm for perm in required_permissions if perm not in user_permissions]
    
    if missing_permissions:
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied. Missing: {', '.join(missing_permissions)}"
        )
    
    return current_user
