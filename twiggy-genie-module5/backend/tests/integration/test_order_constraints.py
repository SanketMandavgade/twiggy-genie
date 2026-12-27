"""The database must refuse inconsistent confirmations and orders, whatever the application does."""
import hashlib
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import insert, text

from app.models import Confirmation, Order, OrderItem, User
from tests.helpers import at, violated
from tests.integration.test_user_constraints import REGULAR

NOW = at(12)


def hx(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def add_user(session) -> uuid.UUID:
    return session.execute(insert(User.__table__).returning(User.__table__.c.id),
                           {**REGULAR, "email": f"{uuid.uuid4().hex}@example.com"}).scalar_one()


def add_confirmation(session, user_id, label="c1", **overrides):
    row = dict(id_hash=hx(label), user_id=user_id, cart_version=1, snapshot_hash=hx("snap"), total=100,
               created_at=NOW, expires_at=NOW + timedelta(minutes=5))
    session.execute(insert(Confirmation.__table__), {**row, **overrides})


def add_order(session, user_id, confirmation="c1", **overrides):
    row = dict(user_id=user_id, restaurant_id="R001", confirmation_hash=hx(confirmation), total=100, prep_minutes=15,
               eta_minutes=30, delivery_address="x", placed_at=NOW)
    return session.execute(insert(Order.__table__).returning(Order.__table__.c.id), {**row, **overrides}).scalar_one()


@pytest.fixture
def s(seeded_db):
    from sqlalchemy.orm import Session
    with Session(seeded_db) as session:
        yield session
        session.rollback()


def test_valid_rows_are_accepted(s):
    user = add_user(s)
    add_confirmation(s, user)
    order = add_order(s, user)
    s.execute(insert(OrderItem.__table__), {"order_id": order, "dish_id": "D0001", "name": "x", "unit_price": 10, "quantity": 2})
    s.flush()


@pytest.mark.parametrize("overrides, constraint", [
    (dict(id_hash="short"), "ck_confirmations_id_hash_format"),
    (dict(id_hash="A" * 64), "ck_confirmations_id_hash_format"),
    (dict(snapshot_hash="zz"), "ck_confirmations_snapshot_hash_format"),
    (dict(second_token_hash="nothex"), "ck_confirmations_second_token_hash_format"),
    (dict(total=0), "ck_confirmations_total_positive"),
    (dict(cart_version=-1), "ck_confirmations_cart_version_non_negative"),
    (dict(max_total=0), "ck_confirmations_max_total_positive"),
    (dict(max_eta_minutes=0), "ck_confirmations_max_eta_positive"),
    (dict(expires_at=NOW), "ck_confirmations_expiry_after_creation"),
    (dict(used_at=NOW, invalidated_at=NOW), "ck_confirmations_used_or_invalidated_not_both"),
    (dict(user_id=uuid.uuid4()), "fk_confirmations_user_id_users"),
])
def test_bad_confirmation_is_rejected(s, overrides, constraint):
    user = add_user(s)
    row = {"user_id": user, **overrides}
    assert violated(s, lambda: add_confirmation(s, **row)) == constraint


def test_a_user_can_have_only_one_live_confirmation(s):
    user = add_user(s)
    add_confirmation(s, user, "first")
    s.flush()
    assert violated(s, lambda: add_confirmation(s, user, "second")) == "uq_confirmations_one_live_per_user"


@pytest.mark.parametrize("retire", [dict(used_at=NOW), dict(invalidated_at=NOW)])
def test_a_second_confirmation_is_fine_once_the_first_is_used_or_replaced(s, retire):
    user = add_user(s)
    add_confirmation(s, user, "first", **retire)
    add_confirmation(s, user, "second")
    s.flush()


def test_different_users_may_each_have_a_live_confirmation(s):
    add_confirmation(s, add_user(s), "a")
    add_confirmation(s, add_user(s), "b")
    s.flush()


def test_one_confirmation_can_produce_at_most_one_order(s):
    user = add_user(s)
    add_confirmation(s, user)
    add_order(s, user)
    s.flush()
    assert violated(s, lambda: add_order(s, user)) == "uq_orders_confirmation_hash"  # the double-placement backstop


@pytest.mark.parametrize("overrides, constraint", [
    (dict(total=0), "ck_orders_total_positive"),
    (dict(prep_minutes=0), "ck_orders_times_consistent"),
    (dict(prep_minutes=40, eta_minutes=30), "ck_orders_times_consistent"),
    (dict(cancelled_at=NOW - timedelta(seconds=1)), "ck_orders_cancelled_after_placed"),
    (dict(restaurant_id="R999"), "fk_orders_restaurant_id_restaurants"),
    (dict(confirmation_hash=hx("never issued")), "fk_orders_confirmation_hash_confirmations"),
    (dict(user_id=uuid.uuid4()), "fk_orders_user_id_users"),
])
def test_bad_order_is_rejected(s, overrides, constraint):
    user = add_user(s)
    add_confirmation(s, user)
    row = {"user_id": user, **overrides} if "user_id" not in overrides else overrides
    assert violated(s, lambda: add_order(s, **row)) == constraint


@pytest.mark.parametrize("overrides, constraint", [
    (dict(quantity=0), "ck_order_items_quantity_range"), (dict(quantity=21), "ck_order_items_quantity_range"),
    (dict(unit_price=0), "ck_order_items_unit_price_positive"), (dict(dish_id="D9999"), "fk_order_items_dish_id_dishes"),
])
def test_bad_order_item_is_rejected(s, overrides, constraint):
    user = add_user(s)
    add_confirmation(s, user)
    order = add_order(s, user)
    row = {"order_id": order, "dish_id": "D0001", "name": "x", "unit_price": 10, "quantity": 1, **overrides}
    assert violated(s, lambda: s.execute(insert(OrderItem.__table__), row)) == constraint


def test_a_dish_appears_once_per_order(s):
    user = add_user(s)
    add_confirmation(s, user)
    order = add_order(s, user)
    row = {"order_id": order, "dish_id": "D0001", "name": "x", "unit_price": 10, "quantity": 1}
    s.execute(insert(OrderItem.__table__), row)
    s.flush()
    assert violated(s, lambda: s.execute(insert(OrderItem.__table__), row)) == "pk_order_items"


def test_deleting_a_user_deletes_their_orders_and_items_but_not_others(s):
    a, b = add_user(s), add_user(s)
    for user, label in ((a, "a"), (b, "b")):
        add_confirmation(s, user, label)
        order = add_order(s, user, label)
        s.execute(insert(OrderItem.__table__), {"order_id": order, "dish_id": "D0001", "name": "x", "unit_price": 10, "quantity": 1})
    s.flush()
    s.execute(text("DELETE FROM orders WHERE user_id = :u"), {"u": a})  # orders go before the user: confirmations are referenced by orders
    s.execute(text("DELETE FROM users WHERE id = :u"), {"u": a})
    assert s.execute(text("SELECT count(*) FROM orders")).scalar() == 1 and s.execute(text("SELECT count(*) FROM order_items")).scalar() == 1


def test_a_dish_that_was_ordered_cannot_be_deleted(s):
    user = add_user(s)
    add_confirmation(s, user)
    order = add_order(s, user)
    s.execute(insert(OrderItem.__table__), {"order_id": order, "dish_id": "D0001", "name": "x", "unit_price": 10, "quantity": 1})
    s.flush()
    assert violated(s, lambda: s.execute(text("DELETE FROM dishes WHERE id = 'D0001'"))) in {"fk_order_items_dish_id_dishes", "fk_cart_items_dish_id_dishes"}
