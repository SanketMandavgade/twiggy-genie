from contextlib import asynccontextmanager

from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import DeclarativeBase

# Explicit constraint names make migrations deterministic and errors readable
# (a violated CHECK reports e.g. ck_dishes_spice_level_range).
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def make_async_engine(url: str) -> AsyncEngine:
    # Same psycopg 3 URL as the sync engine: psycopg supports both modes.
    return create_async_engine(url, pool_pre_ping=True)


@asynccontextmanager
async def committing(session):
    """Commit if the block succeeds; roll back (releasing any row locks) if anything, including a refusal, is raised."""
    try:
        yield
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
