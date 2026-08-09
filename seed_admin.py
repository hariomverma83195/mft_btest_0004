"""
One-off script to seed/update the admin user document in MongoDB.

The /api/admin/login endpoint checks ADMIN_EMAIL/ADMIN_PASSWORD from .env and
issues a JWT with sub=<ADMIN_EMAIL>. Every subsequent request then goes through
get_current_user, which looks the user up by `username == token's sub` in the
`users` collection (unless the sub is the legacy hardcoded "mohak@gmail.com").
So for a custom admin email to work end-to-end, a matching DB user with
role=superadmin must exist. This script creates/updates that record.

Run with: ./venv/bin/python3 seed_admin.py
"""
import asyncio
import os
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()

from auth import get_password_hash
from database import connect_to_mongo, close_mongo_connection, get_database

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@mefit.com")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "Aa123456@")


async def main():
    await connect_to_mongo()
    db = get_database()

    existing = await db.users.find_one({"username": ADMIN_EMAIL})
    doc = {
        "username": ADMIN_EMAIL,
        "email": ADMIN_EMAIL,
        "hashed_password": get_password_hash(ADMIN_PASSWORD),
        "role": "superadmin",
        "plan": "enterprise",
        "is_active": True,
        "usage_count": 0,
    }
    if existing:
        await db.users.update_one({"_id": existing["_id"]}, {"$set": doc})
        print(f"Updated existing admin user: {ADMIN_EMAIL} (_id={existing['_id']})")
    else:
        doc["created_at"] = datetime.utcnow()
        result = await db.users.insert_one(doc)
        print(f"Created admin user: {ADMIN_EMAIL} (_id={result.inserted_id})")

    await close_mongo_connection()


if __name__ == "__main__":
    asyncio.run(main())
