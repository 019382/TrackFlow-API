import logging
import os
from datetime import datetime, timezone
from typing import Optional

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure
import redis.asyncio as redis
from redis.exceptions import RedisError

logger = logging.getLogger("trackflow.database")

MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
CACHE_TTL = int(os.getenv("CACHE_TTL", "3600"))  # 1 hora

mongo_client = AsyncIOMotorClient(
    MONGO_URL,
    maxPoolSize=100,
    minPoolSize=10,
    serverSelectionTimeoutMS=5000,
    tz_aware=True,
)
db = mongo_client.trackflow

deliveries_collection = db.deliveries
events_collection = db.tracking_events

redis_pool = redis.ConnectionPool.from_url(
    REDIS_URL,
    max_connections=100,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
)
redis_client = redis.Redis(connection_pool=redis_pool)

# Lua script atômico: atualiza o Hash no Redis somente se o evento for mais recente
# (ou igual) ao timestamp já armazenado, evitando race condition sob concorrência.
_CONDITIONAL_SET_STATUS_LUA = """
local current_ms = tonumber(redis.call('HGET', KEYS[1], 'updated_at_ms'))
local new_ms = tonumber(ARGV[6])
if (not current_ms) or (new_ms >= current_ms) then
    redis.call('HSET', KEYS[1],
        'tracking_code', ARGV[1],
        'current_status', ARGV[2],
        'last_location', ARGV[3],
        'last_event_description', ARGV[4],
        'updated_at', ARGV[5],
        'updated_at_ms', ARGV[6]
    )
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[7]))
    return 1
end
return 0
"""

_set_status_script = redis_client.register_script(_CONDITIONAL_SET_STATUS_LUA)


def status_cache_key(tracking_code: str) -> str:
    return f"delivery:status:{tracking_code}"


def to_epoch_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


async def set_delivery_status_cache(
    tracking_code: str,
    current_status: str,
    last_location: str,
    last_event_description: str,
    updated_at: datetime,
) -> bool:
    """Atualiza o cache de status no Redis de forma condicional e resiliente a falhas."""
    try:
        updated_at_utc = (
            updated_at.replace(tzinfo=timezone.utc)
            if updated_at.tzinfo is None
            else updated_at.astimezone(timezone.utc)
        )
        updated_at_iso = updated_at_utc.isoformat().replace("+00:00", "Z")
        await _set_status_script(
            keys=[status_cache_key(tracking_code)],
            args=[
                tracking_code,
                current_status,
                last_location,
                last_event_description or "",
                updated_at_iso,
                str(to_epoch_ms(updated_at_utc)),
                str(CACHE_TTL),
            ],
        )
        return True
    except RedisError as exc:
        logger.warning("Falha ao atualizar Redis para %s: %s", tracking_code, exc)
        return False


async def get_delivery_status_cache(tracking_code: str) -> tuple[Optional[dict], bool]:
    """Lê o cache de status no Redis. Retorna (dados_ou_None, redis_disponivel)."""
    try:
        cached = await redis_client.hgetall(status_cache_key(tracking_code))
        if not cached:
            return None, True
        return {
            "tracking_code": cached["tracking_code"],
            "current_status": cached["current_status"],
            "last_location": cached["last_location"],
            "last_event_description": cached.get("last_event_description", ""),
            "updated_at": cached["updated_at"],
        }, True
    except RedisError as exc:
        logger.warning("Falha ao ler Redis para %s: %s", tracking_code, exc)
        return None, False


async def _ensure_index(collection, keys, **kwargs):
    """Cria índice lidando graciosamente com conflito de opções de versões anteriores."""
    try:
        await collection.create_index(keys, **kwargs)
    except OperationFailure as exc:
        # Código 85 (IndexOptionsConflict) ou 86 (IndexKeySpecsConflict)
        if exc.code in (85, 86):
            existing = await collection.index_information()
            key_list = [(keys, 1)] if isinstance(keys, str) else list(keys)
            target_name = kwargs.get("name")
            for idx_name, idx_info in existing.items():
                if idx_name != "_id_" and (
                    idx_name == target_name or list(idx_info.get("key", [])) == key_list
                ):
                    try:
                        await collection.drop_index(idx_name)
                    except OperationFailure:
                        pass
                    break
            await collection.create_index(keys, **kwargs)
        else:
            raise


async def create_indexes():
    # Collection deliveries: índices seguindo a regra ESR (Equality, Sort, Range)
    await _ensure_index(
        deliveries_collection,
        [("tracking_code", 1)],
        unique=True,
        name="idx_deliveries_tracking_code_unique",
    )
    await _ensure_index(
        deliveries_collection,
        [("customer.id", 1), ("updated_at", -1)],
        name="idx_deliveries_customer_updated",
    )
    await _ensure_index(
        deliveries_collection,
        [("current_status", 1), ("updated_at", -1)],
        name="idx_deliveries_status_updated",
    )
    await _ensure_index(
        deliveries_collection,
        [("updated_at", -1)],
        name="idx_deliveries_updated_desc",
    )

    # Collection tracking_events:
    # Índice composto com _id garante paginação por cursor determinística sem empates de milissegundo
    await _ensure_index(
        events_collection,
        [("tracking_code", 1), ("occurred_at", -1), ("_id", -1)],
        name="idx_events_tracking_occurred_id",
    )
    await _ensure_index(
        events_collection,
        [("event_id", 1)],
        unique=True,
        partialFilterExpression={"event_id": {"$type": "string"}},
        name="idx_events_event_id_unique",
    )


async def close_connections():
    await redis_client.aclose()
    mongo_client.close()
