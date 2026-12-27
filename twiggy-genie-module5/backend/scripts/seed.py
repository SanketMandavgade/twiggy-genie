#!/usr/bin/env python3
"""Module 1: load the official dataset into PostgreSQL. Safe to run repeatedly.

    cd backend
    alembic upgrade head          # create the tables first
    python -m scripts.seed

What it guarantees:
  * Validated: the Module 0 inspector must pass first, otherwise nothing is written.
  * Faithful: values are stored exactly as in the JSON files (ids, spice_level 0, ...).
  * Idempotent: a second run inserts and updates nothing.
  * Atomic: one transaction; any failure rolls everything back.
  * Self-checking: before committing, every row is read back and compared with the source.
  * Non-destructive: rows in the database that are not in the dataset are reported, never deleted
    (later tables such as orders will point at dishes).
  * Serialised: a Postgres advisory lock makes two simultaneous seeders (two containers
    starting together) take turns instead of colliding.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine, bindparam, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import make_engine
from app.models import Dish, Restaurant
from scripts.inspect_data import inspect_dataset

ADVISORY_LOCK_KEY = 7_319_001  # any constant; every seeder must use the same one


class SeedError(Exception):
    """The dataset is invalid or the database does not match it after seeding."""


@dataclass
class TableResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    extra_ids: list[str] = field(default_factory=list)  # in the database, not in the dataset


@dataclass
class SeedResult:
    restaurants: TableResult
    dishes: TableResult

    def summary(self) -> str:
        lines = []
        for name, r in (("restaurants", self.restaurants), ("dishes", self.dishes)):
            lines.append(f"{name}: {r.inserted} inserted, {r.updated} updated, {r.unchanged} unchanged")
            if r.extra_ids:
                lines.append(f"  warning: {len(r.extra_ids)} {name} in the database are not in the dataset "
                             f"(left untouched): {', '.join(r.extra_ids[:5])}")
        return "\n".join(lines)


def load_validated(data_dir: Path) -> tuple[list[dict], list[dict]]:
    report = inspect_dataset(data_dir)
    if report.errors:
        codes = ", ".join(sorted({f.code for f in report.errors}))
        raise SeedError(f"dataset failed inspection ({codes}); nothing was written")
    read = lambda name: json.loads((data_dir / name).read_text(encoding="utf-8"))  # noqa: E731
    return read("restaurants.json"), read("dishes.json")


def _sync(session: Session, model, records: list[dict]) -> TableResult:
    table = model.__table__
    columns = [c.name for c in table.columns]
    existing = {row["id"]: dict(row) for row in session.execute(select(table)).mappings()}

    to_insert, to_update, unchanged = [], [], 0
    for record in records:
        current = existing.get(record["id"])
        if current is None:
            to_insert.append(record)
        elif current != record:
            to_update.append(record)
        else:
            unchanged += 1

    if to_insert:
        session.execute(insert(table), to_insert)
    if to_update:
        # Parameter names are prefixed because SQLAlchemy reserves bind names equal to column names in UPDATE.
        stmt = update(table).where(table.c.id == bindparam("pk")).values(
            {c: bindparam(f"v_{c}") for c in columns if c != "id"})
        session.execute(stmt, [{"pk": r["id"], **{f"v_{c}": r[c] for c in columns if c != "id"}} for r in to_update])

    dataset_ids = {r["id"] for r in records}
    return TableResult(len(to_insert), len(to_update), unchanged, sorted(set(existing) - dataset_ids))


def _verify(session: Session, model, records: list[dict], label: str) -> None:
    """Read every row back and compare it with the source, field by field."""
    rows = {row["id"]: dict(row) for row in session.execute(select(model.__table__)).mappings()}
    wrong = [r["id"] for r in records if rows.get(r["id"]) != r]
    if wrong:
        raise SeedError(f"{label}: {len(wrong)} row(s) differ from the dataset after seeding, e.g. {wrong[:3]}")


def seed(engine: Engine, data_dir: Path | None = None) -> SeedResult:
    restaurants, dishes = load_validated(Path(data_dir or get_settings().data_dir))
    with Session(engine) as session, session.begin():  # commits on success, rolls back on any exception
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADVISORY_LOCK_KEY})
        result = SeedResult(
            restaurants=_sync(session, Restaurant, restaurants),  # parents before children (foreign key)
            dishes=_sync(session, Dish, dishes),
        )
        _verify(session, Restaurant, restaurants, "restaurants")
        _verify(session, Dish, dishes, "dishes")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--database-url", default=None)
    args = parser.parse_args(argv)

    engine = make_engine(args.database_url or get_settings().database_url)
    try:
        print(seed(engine, args.data_dir).summary())
    except SeedError as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        hint = " (did you run `alembic upgrade head`?)" if "does not exist" in str(exc) else ""
        print(f"database error: {str(exc).splitlines()[0]}{hint}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
