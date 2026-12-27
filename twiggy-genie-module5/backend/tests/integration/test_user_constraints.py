"""The database itself must refuse inconsistent users and tokens (same method as test_db_integrity)."""
import uuid

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.models import AuthToken, User
from tests.helpers import violated

REGULAR = dict(kind="regular", email="a@example.com", password_hash="$argon2id$x", diet="veg", allergens=[], budget=500,
               city="Pune", address="x", lat=18.5, lng=73.8, location_source="city_centre")
EVAL_USER = {**REGULAR, "kind": "eval", "email": None, "password_hash": None}


def add_user(session, **overrides) -> uuid.UUID:
    return session.execute(insert(User.__table__).returning(User.__table__.c.id), {**REGULAR, **overrides}).scalar_one()


def add_token(session, user_id=None, **overrides):
    row = dict(token_hash="a" * 64, user_id=user_id, kind="web", created_at="2026-01-01", expires_at="2026-01-02")
    session.execute(insert(AuthToken.__table__), {**row, **overrides})


def test_valid_regular_and_eval_users_are_accepted(session):
    add_user(session)
    add_user(session, **EVAL_USER)
    add_user(session, **EVAL_USER)  # many eval users: NULL emails never collide


@pytest.mark.parametrize("overrides, constraint", [
    (dict(email=None), "ck_users_credentials_match_kind"),
    (dict(password_hash=None), "ck_users_credentials_match_kind"),
    (dict(kind="eval"), "ck_users_credentials_match_kind"),
    # An unknown kind breaks two constraints; Postgres reports the alphabetically first one.
    (dict(kind="admin"), "ck_users_credentials_match_kind"),
    (dict(email="A@Example.com"), "ck_users_email_lowercase"),
    (dict(diet="vegan"), "ck_users_diet_valid"),
    (dict(allergens=["sesame"]), "ck_users_allergens_valid"),
    (dict(budget=0), "ck_users_budget_positive"),
    (dict(location_source="gps"), "ck_users_location_source_valid"),
    (dict(lat=91), "ck_users_lat_lng_range"),
])
def test_bad_user_is_rejected_by_the_database(session, overrides, constraint):
    assert violated(session, lambda: add_user(session, **overrides)) == constraint


def test_duplicate_email_is_rejected(session):
    add_user(session)
    assert violated(session, lambda: add_user(session)) == "uq_users_email"


@pytest.mark.parametrize("column", ["diet", "city", "address", "budget", "lat", "lng", "location_source"])
def test_user_columns_are_not_null(session, column):
    with pytest.raises(IntegrityError):
        add_user(session, **{column: None})
        session.flush()


@pytest.mark.parametrize("overrides, constraint", [
    (dict(token_hash="short"), "ck_auth_tokens_token_hash_format"),
    (dict(token_hash="A" * 64), "ck_auth_tokens_token_hash_format"),
    (dict(kind="admin"), "ck_auth_tokens_kind_valid"),
    (dict(expires_at="2025-12-31"), "ck_auth_tokens_expiry_after_creation"),
    (dict(user_id=uuid.uuid4()), "fk_auth_tokens_user_id_users"),
])
def test_bad_token_is_rejected_by_the_database(session, overrides, constraint):
    user_id = add_user(session)
    row = {"user_id": user_id, **overrides}
    assert violated(session, lambda: add_token(session, **row)) == constraint


def test_deleting_a_user_deletes_their_tokens(session):
    user_id = add_user(session)
    add_token(session, user_id)
    session.execute(User.__table__.delete().where(User.__table__.c.id == user_id))
    assert session.execute(AuthToken.__table__.select()).all() == []
