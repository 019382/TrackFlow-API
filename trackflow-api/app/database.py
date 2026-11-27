import os
from motor.motor_asyncio import AsyncIOMotorClient
import redis.asyncio as redis

MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

mongo_client = AsyncIOMotorClient(
    MONGO_URL,
    maxPoolSize=100,
    minPoolSize=10,
    serverSelectionTimeoutMS=5000,
)
db = mongo_client.trackflow

deliveries_collection = db.deliveries
events_collection = db.tracking_events

redis_pool = redis.ConnectionPool.from_url(
    REDIS_URL,
    max_connections=100,
    decode_responses=True,
)
redis_client = redis.Redis(connection_pool=redis_pool)

async def create_indexes():
    await deliveries_collection.create_index("tracking_code", unique=True, background=True)
    await deliveries_collection.create_index([("customer.id", 1), ("updated_at", -1)], background=True)
    await deliveries_collection.create_index([("current_status", 1), ("updated_at", -1)], background=True)
    await deliveries_collection.create_index([("updated_at", -1)], background=True)

    await events_collection.create_index([("tracking_code", 1), ("occurred_at", -1)], background=True)
    await events_collection.create_index("event_id", unique=True, sparse=True, background=True)