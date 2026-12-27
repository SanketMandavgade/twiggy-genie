import json
import shutil
import threading

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.config import get_settings
from app.models import Dish, Restaurant
from scripts import seed as seeder

DATA_DIR = get_settings().data_dir


def source(name: str) -> list[dict]:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def rows(engine, model) -> dict[str, dict]:
    with engine.connect() as conn:
        return {r["id"]: dict(r) for r in conn.execute(select(model.__table__)).mappings()}


def fingerprint(engine) -> str:
    """One hash of both tables' complete contents, to prove a second run changed nothing."""
    with engine.connect() as conn:
        return conn.execute(sa.text(
            "SELECT md5(coalesce((SELECT string_agg(r::text, '|' ORDER BY id) FROM restaurants r), '') || "
            "coalesce((SELECT string_agg(d::text, '|' ORDER BY id) FROM dishes d), ''))")).scalar()


# ---------------------------------------------------------------- fidelity
def test_fresh_seed_inserts_everything(clean_db):
    result = seeder.seed(clean_db)
    assert (result.restaurants.inserted, result.restaurants.updated, result.restaurants.unchanged) == (120, 0, 0)
    assert (result.dishes.inserted, result.dishes.updated, result.dishes.unchanged) == (3000, 0, 0)


def test_every_value_is_stored_exactly_as_in_the_source(seeded_db):
    db_restaurants, db_dishes = rows(seeded_db, Restaurant), rows(seeded_db, Dish)
    for record in source("restaurants.json"):
        assert db_restaurants[record["id"]] == record  # includes lat/lng floats, is_open, description
    for record in source("dishes.json"):
        assert db_dishes[record["id"]] == record  # includes allergens order and spice_level
    assert len(db_restaurants) == 120 and len(db_dishes) == 3000


def test_all_original_ids_are_preserved(seeded_db):
    assert set(rows(seeded_db, Restaurant)) == {r["id"] for r in source("restaurants.json")}
    assert set(rows(seeded_db, Dish)) == {d["id"] for d in source("dishes.json")}


def test_spice_level_zero_is_preserved(seeded_db):
    expected = sum(d["spice_level"] == 0 for d in source("dishes.json"))
    with seeded_db.connect() as conn:
        stored = conn.execute(sa.text("SELECT count(*) FROM dishes WHERE spice_level = 0")).scalar()
    assert expected == 430 and stored == expected


def test_identical_looking_dishes_are_both_kept(seeded_db):
    stored = rows(seeded_db, Dish)
    for pair in (("D0763", "D0774"), ("D2284", "D2286")):
        assert all(i in stored for i in pair)


def test_relationships_are_intact(seeded_db):
    with seeded_db.connect() as conn:
        orphans = conn.execute(sa.text(
            "SELECT count(*) FROM dishes d LEFT JOIN restaurants r ON r.id = d.restaurant_id WHERE r.id IS NULL")).scalar()
        sizes = conn.execute(sa.text("SELECT DISTINCT count(*) FROM dishes GROUP BY restaurant_id")).scalars().all()
    assert orphans == 0 and sizes == [25]


# ------------------------------------------------------------- idempotency
def test_second_run_changes_nothing(clean_db):
    seeder.seed(clean_db)
    before = fingerprint(clean_db)
    again = seeder.seed(clean_db)
    assert (again.restaurants.inserted, again.restaurants.updated, again.restaurants.unchanged) == (0, 0, 120)
    assert (again.dishes.inserted, again.dishes.updated, again.dishes.unchanged) == (0, 0, 3000)
    assert fingerprint(clean_db) == before


def test_drift_in_the_database_is_repaired_and_reported(seeded_db):
    with seeded_db.begin() as conn:
        conn.execute(sa.text("UPDATE dishes SET price = price + 1 WHERE id = 'D0001'"))
        conn.execute(sa.text("UPDATE restaurants SET is_open = NOT is_open WHERE id = 'R001'"))
    result = seeder.seed(seeded_db)
    assert (result.dishes.updated, result.restaurants.updated) == (1, 1)
    assert rows(seeded_db, Dish)["D0001"] == next(d for d in source("dishes.json") if d["id"] == "D0001")
    assert seeder.seed(seeded_db).dishes.updated == 0


def test_extra_rows_are_reported_but_never_deleted(seeded_db):
    with seeded_db.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO dishes SELECT 'D9999', restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, "
            "price, prep_minutes, rating FROM dishes WHERE id = 'D0001'"))
    result = seeder.seed(seeded_db)
    assert result.dishes.extra_ids == ["D9999"]
    assert "D9999" in rows(seeded_db, Dish)
    assert "D9999" in result.summary()


# ----------------------------------------------------- failure behaviour
def test_invalid_dataset_is_refused_before_touching_the_database(clean_db, tmp_path):
    bad = tmp_path / "data"
    shutil.copytree(DATA_DIR, bad)
    dishes = json.loads((bad / "dishes.json").read_text())
    dishes[0]["restaurant_id"] = "R999"
    (bad / "dishes.json").write_text(json.dumps(dishes))
    with pytest.raises(seeder.SeedError, match="failed inspection"):
        seeder.seed(clean_db, bad)
    assert rows(clean_db, Restaurant) == {} and rows(clean_db, Dish) == {}


def test_a_failure_halfway_rolls_everything_back(clean_db, monkeypatch):
    real_sync = seeder._sync

    def explode_on_dishes(session, model, records):
        if model is Dish:
            raise RuntimeError("simulated crash while inserting dishes")
        return real_sync(session, model, records)

    monkeypatch.setattr(seeder, "_sync", explode_on_dishes)
    with pytest.raises(RuntimeError):
        seeder.seed(clean_db)
    assert rows(clean_db, Restaurant) == {}  # the restaurants inserted before the crash are gone


def test_readback_verification_catches_a_wrong_stored_value(clean_db, monkeypatch):
    real_sync = seeder._sync

    def corrupt_after_sync(session, model, records):
        result = real_sync(session, model, records)
        if model is Dish:
            session.execute(sa.text("UPDATE dishes SET price = price + 1 WHERE id = 'D0002'"))
        return result

    monkeypatch.setattr(seeder, "_sync", corrupt_after_sync)
    with pytest.raises(seeder.SeedError, match="differ from the dataset"):
        seeder.seed(clean_db)
    assert rows(clean_db, Dish) == {}  # nothing committed


def test_two_seeders_at_once_both_succeed_and_agree(clean_db):
    outcomes, errors = [], []

    def run():
        try:
            outcomes.append(seeder.seed(clean_db))
        except Exception as exc:  # noqa: BLE001 - the test reports whatever happened
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert sorted(o.dishes.inserted for o in outcomes) == [0, 3000]  # one did the work, the other found it done
    assert len(rows(clean_db, Dish)) == 3000


# --------------------------------------------------------------------- CLI
def test_cli_seeds_and_reports(clean_db, test_url, capsys):
    assert seeder.main(["--database-url", test_url]) == 0
    assert "dishes: 3000 inserted" in capsys.readouterr().out


def test_cli_explains_a_missing_schema(test_url, capsys):
    broken = test_url.rsplit("/", 1)[0] + "/postgres"  # a database that has no catalog tables
    assert seeder.main(["--database-url", broken]) == 1
    assert "alembic upgrade head" in capsys.readouterr().err
