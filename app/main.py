from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import ORJSONResponse
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from redis.exceptions import RedisError

from app.database import (
    close_connections,
    create_indexes,
    db,
    deliveries_collection,
    events_collection,
    get_delivery_status_cache,
    redis_client,
    set_delivery_status_cache,
)
from app.schemas import (
    DeliveryCreate,
    DeliveryResponse,
    EventCreate,
    EventCreateResponse,
    EventsPageResponse,
    HealthResponse,
    QuickStatusResponse,
    normalize_utc,
    to_iso_utc,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_indexes()
    yield
    await close_connections()


app = FastAPI(
    title="TrackFlow API - Rastreamento de Entregas",
    description=(
        "API de alta performance para gerenciamento e rastreamento de entregas com "
        "MongoDB (persistência e histórico em alta escala) e Redis (baixa latência no estado atual)."
    ),
    version="1.1.0",
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)


def serialize_doc(doc: dict) -> dict:
    doc["_id"] = str(doc["_id"])
    return doc


# 0. Healthcheck (MongoDB + Redis)
@app.get("/health", response_model=HealthResponse, tags=["Monitoramento"])
async def health_check():
    mongo_status = "up"
    redis_status = "up"

    try:
        await db.command("ping")
    except PyMongoError:
        mongo_status = "down"

    try:
        await redis_client.ping()
    except RedisError:
        redis_status = "down"

    if mongo_status == "down":
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unhealthy",
                "mongodb": mongo_status,
                "redis": redis_status,
            },
        )

    overall = "ok" if redis_status == "up" else "degraded"
    return {
        "status": overall,
        "mongodb": mongo_status,
        "redis": redis_status,
    }


# 1. Cadastrar uma entrega
@app.post("/deliveries", status_code=201, response_model=DeliveryResponse, tags=["Entregas"])
async def create_delivery(payload: DeliveryCreate):
    now = payload.get_created_at()

    doc = payload.model_dump(exclude={"created_at"})
    doc.update(
        {
            "current_status": "CRIADO",
            "last_location": "Origem - Aguardando postagem",
            "last_event_description": "Pedido registrado no sistema",
            "events_count": 1,
            "created_at": now,
            "updated_at": now,
        }
    )

    try:
        res = await deliveries_collection.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Código de rastreio já cadastrado.")

    # Registra o evento inicial no histórico imutável para manter auditoria consistente
    initial_event = {
        "tracking_code": doc["tracking_code"],
        "status": doc["current_status"],
        "location": doc["last_location"],
        "description": doc["last_event_description"],
        "occurred_at": now,
    }
    await events_collection.insert_one(initial_event)

    # Write-Through condicional no Redis (resiliente a falha do cache)
    await set_delivery_status_cache(
        tracking_code=doc["tracking_code"],
        current_status=doc["current_status"],
        last_location=doc["last_location"],
        last_event_description=doc["last_event_description"],
        updated_at=now,
    )

    doc["_id"] = str(res.inserted_id)
    return doc


# 2. Registrar novo evento de rastreamento
@app.post(
    "/deliveries/{tracking_code}/events",
    status_code=201,
    response_model=EventCreateResponse,
    tags=["Eventos"],
)
async def register_event(tracking_code: str, payload: EventCreate):
    code = tracking_code.strip()
    exists = await deliveries_collection.count_documents({"tracking_code": code}, limit=1)
    if not exists:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")

    occurred_at = payload.get_occurred_at()
    description = payload.description or ""

    event_doc = {
        "tracking_code": code,
        "status": payload.status,
        "location": payload.location,
        "description": description,
        "occurred_at": occurred_at,
    }
    if payload.event_id:
        event_doc["event_id"] = payload.event_id

    # 1. Insere no histórico imutável (auditoria e idempotência via event_id)
    try:
        await events_collection.insert_one(event_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Evento duplicado (event_id já registrado).")

    # 2. Atualização ATÔMICA e CONDICIONAL em deliveries:
    # Só altera o estado atual se este evento for mais recente (ou igual) ao último registrado.
    update_result = await deliveries_collection.find_one_and_update(
        {
            "tracking_code": code,
            "updated_at": {"$lte": occurred_at},
        },
        {
            "$set": {
                "current_status": payload.status,
                "last_location": payload.location,
                "last_event_description": description,
                "updated_at": occurred_at,
            },
            "$inc": {"events_count": 1},
        },
        return_document=ReturnDocument.AFTER,
    )

    # Evento histórico fora de ordem: histórico salvo e contador atualizado, estado atual preservado
    if not update_result:
        await deliveries_collection.update_one(
            {"tracking_code": code},
            {"$inc": {"events_count": 1}},
        )
        return {
            "message": "Evento histórico registrado (estado atual mantido por ser mais recente).",
            "updated_current_state": False,
            "event": serialize_doc(event_doc),
        }

    # 3. Atualiza Redis atomicamente via Lua script (evita stale cache sob concorrência)
    await set_delivery_status_cache(
        tracking_code=code,
        current_status=payload.status,
        last_location=payload.location,
        last_event_description=description,
        updated_at=occurred_at,
    )

    return {
        "message": "Evento registrado com sucesso.",
        "updated_current_state": True,
        "event": serialize_doc(event_doc),
    }


# 5. Listar entregas por situação (rota estática declarada antes de /deliveries/{tracking_code})
@app.get(
    "/deliveries/status/{status}",
    response_model=list[DeliveryResponse],
    tags=["Entregas"],
)
async def list_by_status(
    status: str,
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    normalized_status = status.strip().upper()
    cursor = (
        deliveries_collection.find({"current_status": normalized_status})
        .sort("updated_at", -1)
        .skip(skip)
        .limit(limit)
    )
    return [serialize_doc(doc) async for doc in cursor]


# 3. Consultar uma entrega completa
@app.get("/deliveries/{tracking_code}", response_model=DeliveryResponse, tags=["Entregas"])
async def get_delivery(tracking_code: str):
    delivery = await deliveries_collection.find_one({"tracking_code": tracking_code.strip()})
    if not delivery:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    return serialize_doc(delivery)


# 4. Recuperar os últimos eventos de uma entrega (com Cursor Pagination determinística)
@app.get(
    "/deliveries/{tracking_code}/events",
    response_model=EventsPageResponse,
    tags=["Eventos"],
)
async def get_latest_events(
    tracking_code: str,
    limit: int = Query(20, ge=1, le=500),
    skip: int = Query(0, ge=0),
    before: Optional[datetime] = Query(
        None,
        description="Cursor ISO-8601 (next_cursor) para paginação rápida sem skip",
    ),
    before_id: Optional[str] = Query(
        None,
        description="Tie-breaker ObjectId (next_cursor_id) para desempate no mesmo milissegundo",
    ),
):
    code = tracking_code.strip()
    if before_id and not before:
        raise HTTPException(
            status_code=400,
            detail="O parâmetro 'before_id' requer o parâmetro 'before'.",
        )

    query: dict = {"tracking_code": code}
    if before:
        before_utc = normalize_utc(before)
        if before_id:
            try:
                before_oid = ObjectId(before_id)
            except InvalidId:
                raise HTTPException(status_code=400, detail="Parâmetro 'before_id' inválido.")
            # Usa um único IXSCAN no índice (tracking_code: 1, occurred_at: -1, _id: -1)
            query["occurred_at"] = {"$lte": before_utc}
            query["$or"] = [
                {"occurred_at": {"$lt": before_utc}},
                {"_id": {"$lt": before_oid}},
            ]
        else:
            query["occurred_at"] = {"$lt": before_utc}

    cursor = events_collection.find(query).sort([("occurred_at", -1), ("_id", -1)])
    if not before and skip > 0:
        cursor = cursor.skip(skip)

    events = [serialize_doc(doc) async for doc in cursor.limit(limit)]

    if not events:
        exists = await deliveries_collection.count_documents({"tracking_code": code}, limit=1)
        if not exists:
            raise HTTPException(status_code=404, detail="Entrega não encontrada.")

    next_cursor = to_iso_utc(events[-1]["occurred_at"]) if events else None
    next_cursor_id = events[-1]["_id"] if events else None

    return {
        "tracking_code": code,
        "count": len(events),
        "next_cursor": next_cursor,
        "next_cursor_id": next_cursor_id,
        "events": events,
    }


# 6. Consultar entregas de determinado cliente
@app.get(
    "/customers/{customer_id}/deliveries",
    response_model=list[DeliveryResponse],
    tags=["Clientes"],
)
async def list_by_customer(
    customer_id: str,
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    cursor = (
        deliveries_collection.find({"customer.id": customer_id.strip()})
        .sort("updated_at", -1)
        .skip(skip)
        .limit(limit)
    )
    return [serialize_doc(doc) async for doc in cursor]


# 7. Recuperar entregas atualizadas recentemente
@app.get("/deliveries", response_model=list[DeliveryResponse], tags=["Entregas"])
async def list_recently_updated(
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
    since: Optional[datetime] = Query(
        None,
        description="Filtra entregas atualizadas a partir desta data/hora ISO-8601",
    ),
    status: Optional[str] = Query(
        None,
        description="Filtro opcional por situação atual (ex: EM_TRANSITO)",
    ),
):
    query: dict = {}
    if status:
        query["current_status"] = status.strip().upper()
    if since:
        query["updated_at"] = {"$gte": normalize_utc(since)}

    cursor = (
        deliveries_collection.find(query)
        .sort("updated_at", -1)
        .skip(skip)
        .limit(limit)
    )
    return [serialize_doc(doc) async for doc in cursor]


# 8. Informar rapidamente a situação atual de uma entrega (Redis Cache-Aside + Fallback MongoDB)
@app.get(
    "/deliveries/{tracking_code}/quick-status",
    response_model=QuickStatusResponse,
    tags=["Entregas"],
)
async def get_quick_status(tracking_code: str):
    code = tracking_code.strip()

    cached, redis_available = await get_delivery_status_cache(code)
    if cached:
        cached["source"] = "redis_cache"
        return cached

    # Fallback no MongoDB com projeção enxuta (apenas os campos necessários)
    delivery = await deliveries_collection.find_one(
        {"tracking_code": code},
        {
            "_id": 0,
            "tracking_code": 1,
            "current_status": 1,
            "last_location": 1,
            "last_event_description": 1,
            "updated_at": 1,
        },
    )
    if not delivery:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")

    updated_at_utc = normalize_utc(delivery["updated_at"])
    response_data = {
        "tracking_code": delivery["tracking_code"],
        "current_status": delivery["current_status"],
        "last_location": delivery["last_location"],
        "last_event_description": delivery.get("last_event_description", ""),
        "updated_at": to_iso_utc(updated_at_utc),
    }

    if redis_available:
        await set_delivery_status_cache(
            tracking_code=delivery["tracking_code"],
            current_status=delivery["current_status"],
            last_location=delivery["last_location"],
            last_event_description=delivery.get("last_event_description", ""),
            updated_at=updated_at_utc,
        )
        response_data["source"] = "mongodb_fallback"
    else:
        response_data["source"] = "mongodb_fallback_redis_unavailable"

    return response_data
