import orjson
from datetime import datetime, timezone
from typing import Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import ORJSONResponse
from contextlib import asynccontextmanager
from pymongo.errors import DuplicateKeyError

from app.database import (
    deliveries_collection,
    events_collection,
    redis_client,
    create_indexes,
)
from app.schemas import DeliveryCreate, EventCreate

CACHE_TTL = 3600  # 1 hora

@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_indexes()
    yield

# ORJSONResponse serializa respostas grandes muito mais rápido sob carga
app = FastAPI(
    title="TrackFlow API - High Performance",
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)

def serialize_doc(doc: dict) -> dict:
    doc["_id"] = str(doc["_id"])
    return doc

# 1. Cadastrar uma entrega
@app.post("/deliveries", status_code=201)
async def create_delivery(payload: DeliveryCreate):
    now = payload.created_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    doc = payload.model_dump(exclude={"created_at"})
    doc.update({
        "current_status": "CRIADO",
        "last_location": "Origem - Aguardando postagem",
        "last_event_description": "Pedido registrado no sistema",
        "created_at": now,
        "updated_at": now,
    })

    try:
        res = await deliveries_collection.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Código de rastreio já cadastrado.")

    cache_data = {
        "tracking_code": doc["tracking_code"],
        "current_status": doc["current_status"],
        "last_location": doc["last_location"],
        "updated_at": now.isoformat(),
    }
    await redis_client.setex(
        f"delivery:status:{doc['tracking_code']}",
        CACHE_TTL,
        orjson.dumps(cache_data).decode("utf-8"),
    )

    doc["_id"] = str(res.inserted_id)
    return doc

# 2. Registrar novo evento (blindado contra eventos fora de ordem e duplicados)
@app.post("/deliveries/{tracking_code}/events", status_code=201)
async def register_event(tracking_code: str, payload: EventCreate):
    occurred_at = payload.get_occurred_at()

    event_doc = {
        "tracking_code": tracking_code,
        "status": payload.status,
        "location": payload.location,
        "description": payload.description,
        "occurred_at": occurred_at,
    }
    if payload.event_id:
        event_doc["event_id"] = payload.event_id

    # 1. Insere no histórico imutável (auditoria)
    try:
        await events_collection.insert_one(event_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Evento duplicado (event_id já registrado).")

    # 2. Atualização ATÔMICA e CONDICIONAL em deliveries:
    # Só atualiza o estado atual se este evento for mais recente (ou igual) ao último registrado!
    update_result = await deliveries_collection.find_one_and_update(
        {
            "tracking_code": tracking_code,
            "updated_at": {"$lte": occurred_at},
        },
        {
            "$set": {
                "current_status": payload.status,
                "last_location": payload.location,
                "last_event_description": payload.description,
                "updated_at": occurred_at,
            }
        },
        return_document=True,
    )

    # Se não atualizou, ou a entrega não existe ou chegou um evento antigo fora de ordem
    if not update_result:
        exists = await deliveries_collection.count_documents({"tracking_code": tracking_code}, limit=1)
        if not exists:
            # Remove o evento órfão caso a entrega não exista
            await events_collection.delete_one({"_id": event_doc["_id"]})
            raise HTTPException(status_code=404, detail="Entrega não encontrada.")
        # Entrega existe, mas o evento era mais antigo que o estado atual: histórico salvo, cache intacto!
        return {"message": "Evento histórico registrado (estado atual mantido por ser mais recente)", "event": serialize_doc(event_doc)}

    # 3. Atualiza Redis apenas quando o estado mais recente realmente mudou
    cache_data = {
        "tracking_code": tracking_code,
        "current_status": payload.status,
        "last_location": payload.location,
        "updated_at": occurred_at.isoformat(),
    }
    await redis_client.setex(
        f"delivery:status:{tracking_code}",
        CACHE_TTL,
        orjson.dumps(cache_data).decode("utf-8"),
    )

    return {"message": "Evento registrado com sucesso", "event": serialize_doc(event_doc)}

# 3. Consultar uma entrega completa
@app.get("/deliveries/{tracking_code}")
async def get_delivery(tracking_code: str):
    delivery = await deliveries_collection.find_one({"tracking_code": tracking_code})
    if not delivery:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    return serialize_doc(delivery)

# 4. Recuperar os últimos eventos de uma entrega (com Cursor Pagination opcional para milhares de registros)
@app.get("/deliveries/{tracking_code}/events")
async def get_latest_events(
    tracking_code: str,
    limit: int = Query(20, ge=1, le=500),
    skip: int = Query(0, ge=0),
    before: Optional[datetime] = Query(None, description="Cursor ISO-8601 para paginação rápida sem skip"),
):
    query: dict = {"tracking_code": tracking_code}
    if before:
        if before.tzinfo is None:
            before = before.replace(tzinfo=timezone.utc)
        query["occurred_at"] = {"$lt": before}

    cursor = events_collection.find(query).sort("occurred_at", -1)
    if not before and skip > 0:
        cursor = cursor.skip(skip)

    events = [serialize_doc(doc) async for doc in cursor.limit(limit)]
    next_cursor = events[-1]["occurred_at"].isoformat() if events else None

    return {
        "tracking_code": tracking_code,
        "count": len(events),
        "next_cursor": next_cursor,
        "events": events,
    }

# 5. Listar entregas por situação
@app.get("/deliveries/status/{status}")
async def list_by_status(
    status: str,
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    cursor = (
        deliveries_collection.find({"current_status": status})
        .sort("updated_at", -1)
        .skip(skip)
        .limit(limit)
    )
    return [serialize_doc(doc) async for doc in cursor]

# 6. Consultar entregas de determinado cliente
@app.get("/customers/{customer_id}/deliveries")
async def list_by_customer(
    customer_id: str,
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    cursor = (
        deliveries_collection.find({"customer.id": customer_id})
        .sort("updated_at", -1)
        .skip(skip)
        .limit(limit)
    )
    return [serialize_doc(doc) async for doc in cursor]

# 7. Recuperar entregas atualizadas recentemente
@app.get("/deliveries")
async def list_recently_updated(limit: int = Query(50, ge=1, le=500)):
    cursor = deliveries_collection.find().sort("updated_at", -1).limit(limit)
    return [serialize_doc(doc) async for doc in cursor]

# 8. Informar rapidamente a situação atual de uma entrega (Redis Cache-Aside)
@app.get("/deliveries/{tracking_code}/quick-status")
async def get_quick_status(tracking_code: str):
    cache_key = f"delivery:status:{tracking_code}"
    cached = await redis_client.get(cache_key)

    if cached:
        data = orjson.loads(cached)
        data["source"] = "redis_cache"
        return data

    # Projeção: busca apenas os 4 campos necessários no MongoDB em caso de Cache Miss
    delivery = await deliveries_collection.find_one(
        {"tracking_code": tracking_code},
        {"_id": 0, "tracking_code": 1, "current_status": 1, "last_location": 1, "updated_at": 1},
    )
    if not delivery:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")

    response_data = {
        "tracking_code": delivery["tracking_code"],
        "current_status": delivery["current_status"],
        "last_location": delivery["last_location"],
        "updated_at": delivery["updated_at"].isoformat(),
    }
    await redis_client.setex(
        cache_key,
        CACHE_TTL,
        orjson.dumps(response_data).decode("utf-8"),
    )

    response_data["source"] = "mongodb_fallback"
    return response_data