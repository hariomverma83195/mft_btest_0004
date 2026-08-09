"""
Permission Management Router
Allows superadmin to manage roles and their permissions
"""
from fastapi import APIRouter, HTTPException, Depends, Body
from typing import List, Optional
from datetime import datetime
from bson import ObjectId

from auth import get_current_user
from database import get_database
from permissions import (
    AVAILABLE_PERMISSIONS,
    SYSTEM_ROLE_PERMISSIONS,
    get_user_permissions,
    require_permission
)

router = APIRouter(prefix="/api/permissions", tags=["Permissions"])


@router.get("/available")
async def get_available_permissions(
    current_user: dict = Depends(require_permission("roles:view"))
):
    """
    Get all available permissions in the system
    Only accessible by users with roles:view permission
    """
    return {
        "permissions": [
            {"name": name, "description": desc}
            for name, desc in AVAILABLE_PERMISSIONS.items()
        ]
    }


@router.get("/my-permissions")
async def get_my_permissions(current_user: dict = Depends(get_current_user)):
    """
    Get current user's permissions
    """
    permissions = await get_user_permissions(current_user)
    return {
        "role": current_user.get("role"),
        "permissions": list(permissions)
    }


@router.get("/roles")
async def list_roles_with_permissions(
    current_user: dict = Depends(require_permission("roles:view"))
):
    """
    List all roles with their permissions
    """
    db = get_database()
    
    # System roles (immutable)
    system_roles = [
        {
            "name": role_name,
            "type": "system",
            "permissions": perms,
            "is_editable": False,
            "description": "System role - permissions cannot be modified" if role_name != "superadmin" else "Full system access"
        }
        for role_name, perms in SYSTEM_ROLE_PERMISSIONS.items()
    ]
    
    # Custom roles (editable)
    custom_roles_cursor = db.roles.find()
    custom_roles = await custom_roles_cursor.to_list(length=100)
    
    custom_roles_formatted = [
        {
            "id": str(role["_id"]),
            "name": role["name"],
            "type": "custom",
            "permissions": role.get("permissions", []),
            "is_editable": True,
            "description": role.get("description", "Custom role"),
            "created_at": role.get("created_at"),
            "updated_at": role.get("updated_at")
        }
        for role in custom_roles
    ]
    
    return {
        "system_roles": system_roles,
        "custom_roles": custom_roles_formatted
    }


@router.post("/roles")
async def create_custom_role(
    role_data: dict = Body(...),
    current_user: dict = Depends(require_permission("roles:create"))
):
    """
    Create a new custom role with specified permissions
    Only superadmin can create roles
    """
    db = get_database()
    
    name = role_data.get("name", "").strip().lower()
    description = role_data.get("description", "")
    permissions = role_data.get("permissions", [])
    
    # Validation
    if not name:
        raise HTTPException(status_code=400, detail="Role name is required")
    
    if name in SYSTEM_ROLE_PERMISSIONS:
        raise HTTPException(
            status_code=400,
            detail="Cannot create role with system role name"
        )
    
    # Check if role already exists
    existing_role = await db.roles.find_one({"name": name})
    if existing_role:
        raise HTTPException(
            status_code=400,
            detail=f"Role '{name}' already exists"
        )
    
    # Validate permissions
    invalid_permissions = [p for p in permissions if p not in AVAILABLE_PERMISSIONS]
    if invalid_permissions:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid permissions: {', '.join(invalid_permissions)}"
        )
    
    # Create role
    role_doc = {
        "name": name,
        "description": description,
        "permissions": permissions,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
        "created_by": current_user.get("username")
    }
    
    result = await db.roles.insert_one(role_doc)
    
    return {
        "message": "Role created successfully",
        "role": {
            "id": str(result.inserted_id),
            "name": name,
            "description": description,
            "permissions": permissions
        }
    }


@router.put("/roles/{role_name}")
async def update_role_permissions(
    role_name: str,
    update_data: dict = Body(...),
    current_user: dict = Depends(require_permission("roles:edit"))
):
    """
    Update permissions for a custom role
    Cannot edit system roles
    """
    db = get_database()
    
    # Prevent editing system roles
    if role_name in SYSTEM_ROLE_PERMISSIONS:
        raise HTTPException(
            status_code=403,
            detail="System roles cannot be modified"
        )
    
    # Find the role
    role = await db.roles.find_one({"name": role_name})
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{role_name}' not found")
    
    # Get update fields
    new_permissions = update_data.get("permissions")
    new_description = update_data.get("description")
    
    update_fields = {"updated_at": datetime.utcnow()}
    
    if new_permissions is not None:
        # Validate permissions
        invalid_permissions = [p for p in new_permissions if p not in AVAILABLE_PERMISSIONS]
        if invalid_permissions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid permissions: {', '.join(invalid_permissions)}"
            )
        update_fields["permissions"] = new_permissions
    
    if new_description is not None:
        update_fields["description"] = new_description
    
    # Update role
    await db.roles.update_one(
        {"name": role_name},
        {"$set": update_fields}
    )
    
    return {
        "message": "Role updated successfully",
        "role_name": role_name,
        "updated_fields": list(update_fields.keys())
    }


@router.delete("/roles/{role_name}")
async def delete_custom_role(
    role_name: str,
    current_user: dict = Depends(require_permission("roles:delete"))
):
    """
    Delete a custom role
    Cannot delete system roles or roles currently in use
    """
    db = get_database()
    
    # Prevent deleting system roles
    if role_name in SYSTEM_ROLE_PERMISSIONS:
        raise HTTPException(
            status_code=403,
            detail="System roles cannot be deleted"
        )
    
    # Find the role
    role = await db.roles.find_one({"name": role_name})
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{role_name}' not found")
    
    # Check if any users have this role
    users_with_role = await db.users.count_documents({"role": role_name})
    if users_with_role > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete role. {users_with_role} user(s) currently have this role"
        )
    
    # Delete role
    await db.roles.delete_one({"name": role_name})
    
    return {
        "message": f"Role '{role_name}' deleted successfully"
    }


@router.get("/check/{permission}")
async def check_user_permission(
    permission: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Check if current user has a specific permission
    Useful for frontend to determine UI visibility
    """
    user_permissions = await get_user_permissions(current_user)
    
    return {
        "permission": permission,
        "has_permission": permission in user_permissions,
        "user_role": current_user.get("role")
    }
