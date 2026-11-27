from pydantic import BaseModel, Field
from datetime import datetime, timezone
from typing import Optional

class CustomerSchema(BaseModel):
    id: str
    name: str
    email: Optional[str] = None

class DestinationSchema(BaseModel):
    city: str
    state: str
    address: Optional[str] = None

class DeliveryCreate(BaseModel):
    tracking_code: str = Field(..., example="BR20260001")
    customer: CustomerSchema
    destination: DestinationSchema
    carrier: str = Field(..., example="Loggi Express")
    created_at: Optional[datetime] = None

class EventCreate(BaseModel):
    event_id: Optional[str] = None
    status: str = Field(..., example="EM_TRANSITO")
    location: str = Field(..., example="CD Goiânia - GO")
    description: Optional[str] = ""
    occurred_at: Optional[datetime] = None

    def get_occurred_at(self) -> datetime:
        dt = self.occurred_at or datetime.now(timezone.utc)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt