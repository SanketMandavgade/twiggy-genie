import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field

from app.domain.clock import IST
from app.schemas import Budget, StrictModel, _whole_number
from app.schemas_commerce import CartOut

# Every timestamp is shown in Indian time, whether it was just created or read back from the database.
Instant = Annotated[datetime, AfterValidator(lambda d: d.astimezone(IST))]
EtaLimit = Annotated[int, BeforeValidator(_whole_number), Field(gt=0, le=1000)]


class PreviewRequest(StrictModel):
    max_total: Budget | None = None  # a limit stated in the request; can only lower the profile budget
    max_eta_minutes: EtaLimit | None = None


class PlaceRequest(StrictModel):
    confirmation_id: str = Field(min_length=8, max_length=200)
    second_confirmation_token: str | None = Field(None, max_length=200)


class PreviewOut(BaseModel):
    confirmation_id: str
    expires_at: Instant
    cart: CartOut
    total: int
    eta_minutes: int
    delivery_address: str
    requires_second_confirmation: bool


class PlaceOut(BaseModel):
    status: Literal["PLACED", "SECOND_CONFIRMATION_REQUIRED"]
    total: int
    order_id: uuid.UUID | None = None
    eta_minutes: int | None = None
    placed_at: Instant | None = None
    second_confirmation_token: str | None = None
    expires_at: Instant | None = None
    message: str


class OrderLineOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class TimelineStep(BaseModel):
    status: str
    at: Instant
    reached: bool


class OrderOut(BaseModel):
    order_id: uuid.UUID
    status: str
    restaurant_id: str
    restaurant_name: str
    items: list[OrderLineOut]
    total: int
    eta_minutes: int
    delivery_address: str
    placed_at: Instant
    cancelled_at: Instant | None
    cancellable: bool
    timeline: list[TimelineStep]
