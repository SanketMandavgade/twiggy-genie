"""The database itself must reject bad data. These tests bypass the ORM and write raw rows,
and assert WHICH constraint fired, so a test cannot pass for the wrong reason."""
import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.models import Dish, Restaurant
from tests.helpers import violated

RESTAURANT = dict(id="R001", name="Test Kitchen", city="Pune", cuisine="Chinese", description="d",
                  lat=18.5, lng=73.8, rating=4.0, open_hours="10:00-23:00", is_open=True, price_band=2)
DISH = dict(id="D0001", restaurant_id="R001", name="Test Dish", veg_type="veg", jain_friendly=False,
            spice_level=2, allergens=[], price=100, prep_minutes=15, rating=4.0)


def put(session, model, **overrides):
    session.execute(insert(model.__table__), {**(RESTAURANT if model is Restaurant else DISH), **overrides})


@pytest.fixture
def with_restaurant(session):
    put(session, Restaurant)
    return session


# ---- valid boundary values must be accepted (the 0 is real dataset data)
@pytest.mark.parametrize("overrides", [
    dict(spice_level=0), dict(spice_level=5), dict(rating=0), dict(rating=5), dict(allergens=[]),
    dict(allergens=["dairy", "tree_nut"]), dict(veg_type="egg", allergens=["egg"]),
    dict(veg_type="nonveg", jain_friendly=False), dict(jain_friendly=True, veg_type="veg"),
])
def test_valid_dishes_are_accepted(with_restaurant, overrides):
    put(with_restaurant, Dish, **overrides)
    with_restaurant.flush()


# ---- dishes: each bad value fires one specific named constraint
@pytest.mark.parametrize("overrides, constraint", [
    (dict(id="X0001"), "ck_dishes_id_format"),
    (dict(id="D001"), "ck_dishes_id_format"),
    (dict(veg_type="vegan"), "ck_dishes_veg_type_valid"),
    (dict(allergens=["sesame"]), "ck_dishes_allergens_valid"),
    (dict(allergens=["dairy", "Peanut"]), "ck_dishes_allergens_valid"),
    (dict(jain_friendly=True, veg_type="nonveg", allergens=[]), "ck_dishes_jain_implies_veg"),
    (dict(spice_level=6), "ck_dishes_spice_level_range"),
    (dict(spice_level=-1), "ck_dishes_spice_level_range"),
    (dict(price=0), "ck_dishes_price_positive"),
    (dict(prep_minutes=0), "ck_dishes_prep_minutes_positive"),
    (dict(rating=5.1), "ck_dishes_rating_range"),
    (dict(restaurant_id="R999"), "fk_dishes_restaurant_id_restaurants"),
])
def test_bad_dish_is_rejected_by_the_database(with_restaurant, overrides, constraint):
    assert violated(with_restaurant, lambda: put(with_restaurant, Dish, **overrides)) == constraint


@pytest.mark.parametrize("column", ["name", "veg_type", "allergens", "price", "restaurant_id", "spice_level"])
def test_dish_columns_are_not_null(with_restaurant, column):
    # NOT NULL names no constraint, so just assert the rejection.
    with pytest.raises(IntegrityError):
        put(with_restaurant, Dish, **{column: None})
        with_restaurant.flush()


# ---- restaurants
@pytest.mark.parametrize("overrides, constraint", [
    (dict(id="R01"), "ck_restaurants_id_format"),
    (dict(rating=-0.1), "ck_restaurants_rating_range"),
    (dict(price_band=0), "ck_restaurants_price_band_range"),
    (dict(price_band=5), "ck_restaurants_price_band_range"),
    (dict(open_hours="10-23"), "ck_restaurants_open_hours_format"),
])
def test_bad_restaurant_is_rejected_by_the_database(session, overrides, constraint):
    assert violated(session, lambda: put(session, Restaurant, **overrides)) == constraint


# ---- keys and relationships
def test_duplicate_ids_are_rejected(with_restaurant):
    assert violated(with_restaurant, lambda: put(with_restaurant, Restaurant)) == "pk_restaurants"
    put(with_restaurant, Restaurant)  # session was rolled back; recreate parent
    put(with_restaurant, Dish)
    with_restaurant.flush()
    assert violated(with_restaurant, lambda: put(with_restaurant, Dish)) == "pk_dishes"


def test_a_restaurant_with_dishes_cannot_be_deleted(with_restaurant):
    put(with_restaurant, Dish)
    with_restaurant.flush()
    assert violated(with_restaurant, lambda: with_restaurant.execute(
        Restaurant.__table__.delete().where(Restaurant.__table__.c.id == "R001"))) == "fk_dishes_restaurant_id_restaurants"


def test_dish_restaurant_pair_is_unique_for_future_composite_foreign_keys(session):
    from sqlalchemy import inspect
    uniques = {u["name"]: u["column_names"] for u in inspect(session.get_bind()).get_unique_constraints("dishes")}
    assert uniques == {"uq_dishes_id_restaurant_id": ["id", "restaurant_id"]}
