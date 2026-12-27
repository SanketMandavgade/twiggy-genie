import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from app.db import Base
from tests.conftest import alembic_config


def test_upgrade_creates_the_catalog_tables(engine):
    assert {"restaurants", "dishes", "alembic_version"} <= set(sa.inspect(engine).get_table_names())


def test_models_and_migrations_describe_the_same_schema(engine):
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == []


def test_every_check_constraint_in_the_models_exists_in_the_database(engine):
    declared = {c.name for t in Base.metadata.tables.values() for c in t.constraints
                if isinstance(c, sa.CheckConstraint)}
    with engine.connect() as conn:
        in_db = {r[0] for r in conn.execute(sa.text("SELECT conname FROM pg_constraint WHERE contype = 'c' AND conrelid <> 0"))}
    assert declared and declared == in_db


def test_downgrade_then_upgrade_round_trips(engine, test_url):
    cfg = alembic_config(test_url)
    try:
        command.downgrade(cfg, "base")
        assert not {"restaurants", "dishes"} & set(sa.inspect(engine).get_table_names())
    finally:
        command.upgrade(cfg, "head")
    assert {"restaurants", "dishes"} <= set(sa.inspect(engine).get_table_names())
