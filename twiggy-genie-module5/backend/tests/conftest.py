"""Shared fixtures. Database tests run against TEST_DATABASE_URL, a real PostgreSQL
(never SQLite: CHECK regexes, arrays, locks and constraint names are Postgres behaviour)."""
from contextlib import ExitStack
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import make_engine
from app.main import create_app
from scripts.seed import seed

BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # configparser treats % specially
    return cfg


@pytest.fixture(scope="session")
def test_url() -> str:
    url = get_settings().test_database_url
    name = sa.engine.make_url(url).database or ""
    # These tests drop and recreate the schema. Refuse anything that is not clearly a test database.
    if not name.endswith("_test"):
        pytest.exit(f"Refusing to run: TEST_DATABASE_URL database {name!r} must end with '_test'", returncode=2)
    return url


@pytest.fixture(scope="session")
def engine(test_url):
    """A test database with the schema built by the real migrations."""
    eng = make_engine(test_url)
    with eng.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))
    command.upgrade(alembic_config(test_url), "head")
    yield eng
    eng.dispose()


@pytest.fixture
def clean_db(engine):
    """Empty tables before each test."""
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE auth_tokens, users, dishes, restaurants CASCADE"))
    return engine


@pytest.fixture
def seeded_db(clean_db):
    seed(clean_db)
    return clean_db


@pytest.fixture
def session(clean_db):
    with Session(clean_db) as s:
        yield s
        s.rollback()


@pytest.fixture
def client_factory(engine, test_url):
    """Build API clients (with the real app) against the test database: catalog seeded, no users."""
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE auth_tokens, users CASCADE"))
        seeded = conn.execute(sa.text("SELECT count(*) FROM restaurants")).scalar() == 120
    if not seeded:
        seed(engine)
    stack = ExitStack()

    def make(clock=None, **settings) -> TestClient:
        app = create_app(Settings(_env_file=None, database_url=test_url, **settings), clock=clock)
        return stack.enter_context(TestClient(app))  # runs startup/shutdown, so connections are closed

    yield make
    stack.close()


@pytest.fixture
def client(client_factory):
    return client_factory()
