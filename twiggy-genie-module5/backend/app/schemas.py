import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, StringConstraints, model_validator

from app.domain.vocab import normalize_allergens, normalize_diet


def _whole_number(value):
    # JSON 500 and 500.0 are accepted; true, "500" and 500.5 are not (True would otherwise become 1).
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a whole number")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("must be a whole number")
    return int(value)


def _diet(value):
    if not isinstance(value, str):
        raise ValueError("diet must be a string")
    return normalize_diet(value)


def _allergens(value):
    if not isinstance(value, list) or len(value) > 20 or not all(isinstance(v, str) for v in value):
        raise ValueError("allergens must be a list of strings")
    return normalize_allergens(value)


Budget = Annotated[int, BeforeValidator(_whole_number), Field(gt=0, le=1_000_000)]
Diet = Annotated[str, BeforeValidator(_diet)]
Allergens = Annotated[list[str], BeforeValidator(_allergens)]
City = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are errors, never silently ignored


class SignupRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)  # upper bound: hashing cost must not be attacker-controlled
    diet: Diet
    allergens: Allergens = []
    city: City
    budget: Budget
    address: Address | None = None


class LoginRequest(StrictModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class EvalTokenRequest(BaseModel):
    """The organisers' contract. Extra fields are ignored so a client that sends more still works."""
    model_config = ConfigDict(extra="ignore")
    diet: Diet
    allergens: Allergens = []
    city: City
    budget: Budget


class EvalTokenResponse(BaseModel):
    token: str  # exactly {"token": "..."}


class ProfileUpdate(StrictModel):
    diet: Diet | None = None
    allergens: Allergens | None = None
    city: City | None = None
    budget: Budget | None = None
    address: Address | None = None
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def _no_explicit_nulls(self):
        nulls = [f for f in self.model_fields_set if getattr(self, f) is None]
        if nulls:
            raise ValueError(f"{', '.join(sorted(nulls))} cannot be null")
        return self


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)  # note: no password_hash field exists here
    id: uuid.UUID
    kind: str
    email: str | None
    diet: str
    allergens: list[str]
    city: str
    budget: int
    address: str
    lat: float
    lng: float
    location_source: str
    created_at: datetime


class TokenOut(BaseModel):
    token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserOut


class McpTokenOut(BaseModel):
    token: str
    token_type: str = "bearer"
    expires_at: datetime
