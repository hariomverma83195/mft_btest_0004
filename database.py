"""
MongoDB database connection and client setup
"""
from motor.motor_asyncio import AsyncIOMotorClient
from typing import Optional
import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# MongoDB connection settings
MONGODB_URL = os.getenv("MONGODB_URL", "mongodb://localhost:27017")
DATABASE_NAME = os.getenv("DATABASE_NAME", "vton_db")

# TEAM_001: Security fix — TLS cert validation must be ON by default.
# Only set MONGO_TLS_ALLOW_INVALID=true in .env for local dev with
# self-signed certificates. Never set this to true in production.
_tls_allow_invalid = os.getenv("MONGO_TLS_ALLOW_INVALID", "false").lower() == "true"

# Global database client
client: Optional[AsyncIOMotorClient] = None
database = None


async def connect_to_mongo():
    """Connect to MongoDB"""
    global client, database
    try:
        client = AsyncIOMotorClient(
            MONGODB_URL,
            tlsAllowInvalidCertificates=_tls_allow_invalid,
            serverSelectionTimeoutMS=10000,
            connectTimeoutMS=10000,
            socketTimeoutMS=10000,
            retryWrites=True,
            w='majority'
        )
        database = client[DATABASE_NAME]
        # Test connection
        await client.admin.command('ping')
        print(f"✅ Connected to MongoDB: {DATABASE_NAME}")
        if _tls_allow_invalid:
            print("⚠️  WARNING: TLS certificate validation is DISABLED (MONGO_TLS_ALLOW_INVALID=true).")
    except Exception as e:
        print(f"❌ Could not connect to MongoDB: {e}")
        print("⚠️  Please check:")
        print("   1. MongoDB Atlas IP whitelist (allow 0.0.0.0/0)")
        print("   2. Connection string in .env file")
        print("   3. Network/firewall settings")
        raise


async def close_mongo_connection():
    """Close MongoDB connection"""
    global client
    if client:
        client.close()
        print("Closed MongoDB connection")


def get_database():
    """Get database instance"""
    return database
