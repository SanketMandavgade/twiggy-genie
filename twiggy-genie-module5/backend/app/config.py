from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from typing import Annotated

from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


def normalize_database_url(url: str) -> str:
    """Hosts such as Render hand out postgres:// or postgresql:// URLs.
    SQLAlchemy needs the driver named explicitly (psycopg v3)."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Settings(BaseSettings):
    # Environment variables win over .env; names are the upper-case field names.
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    database_url: str = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy"
    test_database_url: str = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_test"
    data_dir: Path = REPO_ROOT / "data"

    # Delivery: ETA = preparation time + straight-line distance at this speed (our assumption, see docs).
    travel_speed_kmh: float = Field(20.0, gt=0)
    # False: only the dataset's is_open flag decides. True: also require the current IST time to be inside open_hours.
    enforce_open_hours: bool = False

    # Orders: how long a preview stays valid, and how fast the status simulator runs (60 = one real second per minute).
    confirmation_ttl_seconds: int = Field(300, gt=0)
    order_sim_speed: float = Field(1.0, gt=0)

    # MCP over HTTP. PUBLIC_BASE_URL is where clients reach this server; its host is always an allowed Host header.
    # MCP_ALLOWED_HOSTS / MCP_ALLOWED_ORIGINS are comma-separated; '*' as a port wildcard is allowed ("127.0.0.1:*").
    public_base_url: str = "http://localhost:8000"
    mcp_allowed_hosts: Annotated[list[str], NoDecode] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    mcp_allowed_origins: Annotated[list[str], NoDecode] = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]

    @field_validator("mcp_allowed_hosts", "mcp_allowed_origins", mode="before")
    @classmethod
    def _split_commas(cls, value):
        return [v.strip() for v in value.split(",") if v.strip()] if isinstance(value, str) else value

    # The eval endpoint is open by contract (no auth), so it can be switched off and is rate limited.
    enable_eval_endpoint: bool = True
    eval_token_ttl_hours: int = 24
    web_token_ttl_days: int = 7
    mcp_token_ttl_days: int = 30
    # Requests per minute per client IP (in memory: correct for one server process).
    login_rate_limit: int = 10
    signup_rate_limit: int = 10
    eval_rate_limit: int = 120

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_database_url(value)


@lru_cache
def get_settings() -> Settings:
    return Settings()
