"""
One-off script to seed/update seeded accounts in MongoDB.

Users seeded:
  - admin@mefit.in    → db.users     role=superadmin, plan=enterprise
  - business@mefit.in → db.businesses  status=active,   plan=business

Run with: ./venv/bin/python3 seed_admin.py
"""
import asyncio
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()

from auth import get_password_hash
from database import connect_to_mongo, close_mongo_connection, get_database


async def seed_admin(db):
    email = "admin@mefit.in"
    password = "Aa123456@"
    doc = {
        "username": email,
        "email": email,
        "hashed_password": get_password_hash(password),
        "role": "superadmin",
        "plan": "enterprise",
        "is_active": True,
        "usage_count": 0,
    }
    existing = await db.users.find_one({"username": email})
    if existing:
        await db.users.update_one({"_id": existing["_id"]}, {"$set": doc})
        print(f"  Updated admin user : {email} (role=superadmin, _id={existing['_id']})")
    else:
        doc["created_at"] = datetime.utcnow()
        result = await db.users.insert_one(doc)
        print(f"  Created admin user : {email} (role=superadmin, _id={result.inserted_id})")


async def seed_business(db):
    email = "business@mefit.in"
    password = "Aa123456@"
    doc = {
        "business_name": "MeFit Business",
        "contact_name": "Business Admin",
        "email": email,
        "phone": "",
        "website": "",
        "app_url": "",
        "business_type": "other",
        "monthly_volume": "0",
        "use_case": "internal",
        "notes": "Seeded by seed_admin.py",
        "hashed_password": get_password_hash(password),
        "status": "active",          # must be active — login rejects suspended only
        "plan": "business",
        "wallet_balance": 0,
        "total_wallet_spent": 0,
        "admin_notes": "",
        "updated_at": datetime.utcnow(),
    }
    existing = await db.businesses.find_one({"email": email})
    if existing:
        await db.businesses.update_one({"_id": existing["_id"]}, {"$set": doc})
        print(f"  Updated business   : {email} (status=active, _id={existing['_id']})")
    else:
        doc["created_at"] = datetime.utcnow()
        result = await db.businesses.insert_one(doc)
        print(f"  Created business   : {email} (status=active, _id={result.inserted_id})")

    # Also remove any stale entry from db.users that was incorrectly inserted earlier
    stale = await db.users.find_one({"username": email})
    if stale:
        await db.users.delete_one({"_id": stale["_id"]})
        print(f"  Removed stale users entry for {email}")


async def main():
    await connect_to_mongo()
    db = get_database()

    print("Seeding accounts...")
    await seed_admin(db)
    await seed_business(db)
    print("Done.")

    await close_mongo_connection()


if __name__ == "__main__":
    asyncio.run(main())
