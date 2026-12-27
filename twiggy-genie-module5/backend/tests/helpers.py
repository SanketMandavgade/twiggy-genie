import asyncio

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import make_async_engine
from app.services.auth import authenticate

SIGNUP = dict(email="Asha@Example.com", password="correct horse battery", diet="veg",
              allergens=["peanut"], city="Pune", budget=500)
EVAL = dict(diet="veg", allergens=[], city="Pune", budget=500)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def signup(client, **overrides) -> dict:
    response = client.post("/api/auth/signup", json={**SIGNUP, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


def query(engine, sql: str, **params):
    with engine.connect() as conn:
        return conn.execute(sa.text(sql), params).all()


def run_sql(engine, sql: str, **params) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(sql), params)


def authenticate_sync(url: str, token: str, kinds: set[str]):
    """Call the same authenticate() the MCP server will use, outside HTTP."""
    async def run():
        engine = make_async_engine(url)
        try:
            async with async_sessionmaker(engine)() as session:
                return await authenticate(session, token, kinds)
        finally:
            await engine.dispose()
    return asyncio.run(run())


def violated(session, run) -> str:
    """Run a statement that must fail; return the name of the constraint the database reports."""
    with pytest.raises(IntegrityError) as info:
        run()
        session.flush()
    session.rollback()
    return info.value.orig.diag.constraint_name


# ---------------------------------------------------------------- Module 3 helpers
import itertools  # noqa: E402

_user_numbers = itertools.count(1)


def new_user(client, **overrides) -> dict:
    """Sign up a fresh user (default: nonveg, no allergens, Pune, budget 5000) and return auth headers."""
    body = {"email": f"user{next(_user_numbers)}@example.com", "diet": "nonveg", "allergens": [],
            "city": "Pune", "budget": 5000, **overrides}
    return bearer(signup(client, **body)["token"])


def rows(engine, sql: str, **params) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sa.text(sql), params).mappings()]


DISH_COLUMNS = ("d.id, d.restaurant_id, d.name, d.price, d.prep_minutes, d.spice_level, d.allergens, "
                "d.veg_type, d.jain_friendly, d.rating, r.city, r.name AS restaurant_name")


def pick(engine, where: str = "true", *, city: str | None = "Pune", open_only: bool = True, n: int = 1,
         skip: int = 0, order: str = "d.price, d.id"):
    """Real dish(es) from the dataset matching a SQL condition (test-written SQL, never user input).
    Cheapest first, so results are deterministic."""
    sql = (f"SELECT {DISH_COLUMNS} FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
           f"WHERE ({where}) AND (CAST(:city AS text) IS NULL OR r.city = CAST(:city AS text)) AND (NOT CAST(:open_only AS boolean) OR r.is_open) "
           f"ORDER BY {order} OFFSET :skip LIMIT :n")
    found = rows(engine, sql, city=city, open_only=open_only, n=n, skip=skip)
    assert len(found) == n, f"test data: not enough dishes matching {where!r} in {city}"
    return found[0] if n == 1 else found


def same_restaurant_pair(engine, where_a: str, where_b: str, city: str = "Pune"):
    """Two dishes (a, b) from one open restaurant, a matching where_a and b matching where_b."""
    sql = (f"SELECT a.id AS a, b.id AS b, a.price AS a_price, b.price AS b_price, a.restaurant_id "
           f"FROM dishes a JOIN dishes b ON a.restaurant_id = b.restaurant_id AND a.id <> b.id "
           f"JOIN restaurants r ON r.id = a.restaurant_id "
           f"WHERE r.city = :city AND r.is_open AND ({where_a.replace('d.', 'a.')}) AND ({where_b.replace('d.', 'b.')}) "
           f"ORDER BY a.id, b.id LIMIT 1")
    found = rows(engine, sql, city=city)
    assert found, f"test data: no restaurant in {city} has dishes matching both {where_a!r} and {where_b!r}"
    return found[0]


# ---------------------------------------------------------------- Module 4 helpers
from datetime import datetime  # noqa: E402

from app.domain.clock import IST  # noqa: E402


def at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 24, hour, minute, second, tzinfo=IST)


def fill(client, headers, *items):
    """Put (dish_id, quantity) pairs in the cart."""
    for dish_id, quantity in items:
        response = client.post("/api/cart/items", headers=headers, json={"dish_id": dish_id, "quantity": quantity})
        assert response.status_code == 200, response.text


def preview(client, headers, **body):
    return client.post("/api/orders/preview", headers=headers, json=body)


def place(client, headers, confirmation_id, token=None):
    body = {"confirmation_id": confirmation_id, **({"second_confirmation_token": token} if token else {})}
    return client.post("/api/orders", headers=headers, json=body)


def code(response) -> str:
    return response.json()["detail"]["code"]


def find_total(engine, target: int, city: str = "Pune") -> list[tuple[str, int]]:
    """(dish_id, quantity) pairs from one open restaurant whose cart total is exactly `target` rupees.
    Any dish may be used, so order it with a nonveg user who has no allergens."""
    dishes = rows(engine, "SELECT d.id, d.restaurant_id, d.price FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                          "WHERE r.city = :c AND r.is_open "
                          "ORDER BY d.restaurant_id, d.id", c=city)
    by_restaurant: dict[str, list[dict]] = {}
    for d in dishes:
        by_restaurant.setdefault(d["restaurant_id"], []).append(d)
    for menu in by_restaurant.values():
        for a in menu:
            for qa in range(1, 21):
                rest = target - qa * a["price"]
                if rest == 0:
                    return [(a["id"], qa)]
                for b in menu:
                    if b["id"] != a["id"] and rest > 0 and rest % b["price"] == 0 and rest // b["price"] <= 20:
                        return [(a["id"], qa), (b["id"], rest // b["price"])]
    raise AssertionError(f"test data: no cart in {city} totals exactly {target}")
