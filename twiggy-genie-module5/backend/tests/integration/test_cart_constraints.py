"""The database itself must keep carts consistent, whatever the application code does."""
import uuid

import pytest
from sqlalchemy import insert, text

from app.models import Cart, CartItem, User
from tests.helpers import violated
from tests.integration.test_user_constraints import REGULAR

DISH_A, DISH_B = "D0001", "D0026"  # D0001 belongs to R001; D0026 to R002 (25 dishes per restaurant, in order)


def add_user(session) -> uuid.UUID:
    return session.execute(insert(User.__table__).returning(User.__table__.c.id),
                           {**REGULAR, "email": f"{uuid.uuid4().hex}@example.com"}).scalar_one()


def add_cart(session, user_id, restaurant_id="R001", **overrides):
    session.execute(insert(Cart.__table__), {"user_id": user_id, "restaurant_id": restaurant_id, **overrides})


def add_item(session, user_id, dish_id=DISH_A, restaurant_id="R001", quantity=1):
    session.execute(insert(CartItem.__table__), {"user_id": user_id, "dish_id": dish_id, "restaurant_id": restaurant_id,
                                                 "quantity": quantity})


@pytest.fixture
def seeded_session(seeded_db):
    from sqlalchemy.orm import Session
    with Session(seeded_db) as s:
        yield s
        s.rollback()


def test_the_test_data_assumption_holds(seeded_session):
    rows = dict(seeded_session.execute(text("SELECT id, restaurant_id FROM dishes WHERE id IN ('D0001', 'D0026')")).all())
    assert rows == {"D0001": "R001", "D0026": "R002"}


def test_a_valid_cart_with_a_line_is_accepted(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    add_item(seeded_session, user)
    seeded_session.flush()


@pytest.mark.parametrize("quantity", [0, -1, 21])
def test_line_quantity_must_be_between_1_and_20(seeded_session, quantity):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    assert violated(seeded_session, lambda: add_item(seeded_session, user, quantity=quantity)) == "ck_cart_items_quantity_range"


def test_a_line_cannot_pair_a_dish_with_the_wrong_restaurant(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user, "R001")
    # D0026 is R002's dish but the line claims R001: the dish/restaurant pair does not exist
    assert violated(seeded_session, lambda: add_item(seeded_session, user, DISH_B, "R001")) == "fk_cart_items_dish_id_dishes"


def test_a_line_must_belong_to_the_carts_restaurant(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user, "R001")
    # a perfectly valid R002 dish, but the cart is for R001
    assert violated(seeded_session, lambda: add_item(seeded_session, user, DISH_B, "R002")) == "fk_cart_items_user_id_carts"


def test_an_empty_restaurantless_cart_cannot_hold_lines(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user, None)
    assert violated(seeded_session, lambda: add_item(seeded_session, user)) == "fk_cart_items_user_id_carts"


def test_a_cart_cannot_change_restaurant_while_it_still_has_lines(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    add_item(seeded_session, user)
    seeded_session.flush()
    assert violated(seeded_session, lambda: seeded_session.execute(
        text("UPDATE carts SET restaurant_id = 'R002' WHERE user_id = :u"), {"u": user})) == "fk_cart_items_user_id_carts"


def test_a_dish_appears_once_per_cart(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    add_item(seeded_session, user)
    seeded_session.flush()
    assert violated(seeded_session, lambda: add_item(seeded_session, user)) == "pk_cart_items"


@pytest.mark.parametrize("overrides, constraint", [
    (dict(version=-1), "ck_carts_version_non_negative"),
    (dict(required_diet="vegan"), "ck_carts_required_diet_valid"),
    (dict(extra_allergens=["sesame"]), "ck_carts_extra_allergens_valid"),
    (dict(restaurant_id="R999"), "fk_carts_restaurant_id_restaurants"),
])
def test_bad_cart_values_are_rejected(seeded_session, overrides, constraint):
    user = add_user(seeded_session)
    assert violated(seeded_session, lambda: add_cart(seeded_session, user, **{"restaurant_id": "R001", **overrides})) == constraint


def test_one_cart_per_user(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    seeded_session.flush()
    assert violated(seeded_session, lambda: add_cart(seeded_session, user)) == "pk_carts"


def test_dishes_in_use_cannot_be_deleted(seeded_session):
    user = add_user(seeded_session)
    add_cart(seeded_session, user)
    add_item(seeded_session, user)
    seeded_session.flush()
    assert violated(seeded_session, lambda: seeded_session.execute(text("DELETE FROM dishes WHERE id = 'D0001'"))) == "fk_cart_items_dish_id_dishes"
