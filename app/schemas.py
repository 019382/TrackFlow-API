from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def normalize_utc(dt: Optional[datetime] = None) -> datetime:
    """Normaliza datetime para UTC com precisão de milissegundos (compatível com BSON Date)."""
    value = dt or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1000) * 1000)


def to_iso_utc(dt: datetime) -> str:
    """Formata datetime em ISO-8601 UTC com sufixo 'Z' (seguro para query strings sem URL-encoding de '+')."""
    return normalize_utc(dt).isoformat().replace("+00:00", "Z")


class CustomerSchema(BaseModel):
    id: str = Field(..., min_length=1, examples=["cli_001"])
    name: str = Field(..., min_length=1, examples=["Maria Silva"])
    email: Optional[str] = Field(None, examples=["maria.silva@exemplo.com"])

    @field_validator("id", "name")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Campo obrigatório não pode ser vazio.")
        return cleaned


class DestinationSchema(BaseModel):
    city: str = Field(..., min_length=1, examples=["Palmas"])
    state: str = Field(..., min_length=2, max_length=2, examples=["TO"])
    address: Optional[str] = Field(None, examples=["Quadra 104 Sul, Av. JK, 120"])

    @field_validator("city")
    @classmethod
    def strip_city(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Cidade não pode ser vazia.")
        return cleaned

    @field_validator("state")
    @classmethod
    def normalize_state(cls, value: str) -> str:
        return value.strip().upper()


class DeliveryCreate(BaseModel):
    tracking_code: str = Field(..., min_length=1, examples=["BR20260001"])
    customer: CustomerSchema
    destination: DestinationSchema
    carrier: str = Field(..., min_length=1, examples=["Loggi Express"])
    created_at: Optional[datetime] = None

    @field_validator("tracking_code", "carrier")
    @classmethod
    def strip_fields(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Campo obrigatório não pode ser vazio.")
        return cleaned

    def get_created_at(self) -> datetime:
        return normalize_utc(self.created_at)


class EventCreate(BaseModel):
    event_id: Optional[str] = Field(None, examples=["evt-2026-0001"])
    status: str = Field(..., min_length=1, examples=["EM_TRANSITO"])
    location: str = Field(..., min_length=1, examples=["CD Goiânia - GO"])
    description: Optional[str] = Field("", examples=["Objeto em transferência entre unidades"])
    occurred_at: Optional[datetime] = None

    @field_validator("event_id")
    @classmethod
    def normalize_event_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("status")
    @classmethod
    def normalize_status(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("Status não pode ser vazio.")
        return cleaned

    @field_validator("location")
    @classmethod
    def strip_location(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Localização não pode ser vazia.")
        return cleaned

    def get_occurred_at(self) -> datetime:
        return normalize_utc(self.occurred_at)


class DeliveryResponse(BaseModel):
    id: str = Field(..., alias="_id")
    tracking_code: str
    customer: CustomerSchema
    destination: DestinationSchema
    carrier: str
    current_status: str
    last_location: str
    last_event_description: Optional[str] = ""
    events_count: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = {"populate_by_name": True}


class EventResponse(BaseModel):
    id: str = Field(..., alias="_id")
    tracking_code: str
    event_id: Optional[str] = None
    status: str
    location: str
    description: Optional[str] = ""
    occurred_at: datetime

    model_config = {"populate_by_name": True}


class EventCreateResponse(BaseModel):
    message: str
    updated_current_state: bool
    event: EventResponse


class EventsPageResponse(BaseModel):
    tracking_code: str
    count: int
    next_cursor: Optional[str] = None
    next_cursor_id: Optional[str] = None
    events: list[EventResponse]


class QuickStatusResponse(BaseModel):
    tracking_code: str
    current_status: str
    last_location: str
    last_event_description: str = ""
    updated_at: str
    source: str


class HealthResponse(BaseModel):
    status: str
    mongodb: str
    redis: str
