import asyncio
from datetime import datetime

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import make_async_engine
from app.domain.clock import IST
from app.errors import CommerceError
from app.models import User
from app.schemas_commerce import AddToCartRequest
from app.services.cart import add_to_cart
from app.services.catalog import Context
from tests.helpers import new_user, pick, rows


def add(client, h, dish_id, **body):
    return client.post("/api/cart/items", headers=h, json={"dish_id": dish_id, **body})


def cart(client, h):
    return client.get("/api/cart", headers=h).json()


def test_two_users_have_completely_separate_carts(client, engine):
    dish = pick(engine)
    a, b = new_user(client), new_user(client)
    add(client, a, dish["id"], quantity=5)
    add(client, b, dish["id"])
    assert [i["quantity"] for i in cart(client, a)["items"]] == [5]
    assert [i["quantity"] for i in cart(client, b)["items"]] == [1]
    add(client, a, dish["id"], mode="set", quantity=2)
    assert [i["quantity"] for i in cart(client, b)["items"]] == [1] and cart(client, b)["version"] == 1


def test_removing_or_clearing_one_users_cart_never_touches_anothers(client, engine):
    dish = pick(engine)
    a, b = new_user(client), new_user(client)
    add(client, a, dish["id"], quantity=2)
    add(client, b, dish["id"], quantity=3)
    client.delete(f"/api/cart/items/{dish['id']}", headers=a)
    client.delete("/api/cart", headers=a)
    assert [i["quantity"] for i in cart(client, b)["items"]] == [3]


def test_each_user_is_judged_by_their_own_profile(client, engine):
    plain = pick(engine, "d.veg_type = 'veg' AND NOT d.jain_friendly")
    jain, veg = new_user(client, diet="jain"), new_user(client, diet="veg")
    assert add(client, jain, plain["id"]).status_code == 409
    assert add(client, veg, plain["id"]).status_code == 200
    assert cart(client, jain)["items"] == []


def test_the_cart_belongs_to_the_token_holder_and_no_user_id_is_accepted(client, engine):
    dish = pick(engine)
    a, b = new_user(client), new_user(client)
    b_id = client.get("/api/me", headers=b).json()["id"]
    add(client, b, dish["id"])
    assert cart(client, a)["items"] == []
    assert client.get("/api/cart", headers=a, params={"user_id": b_id}).json()["items"] == []
    assert add(client, a, dish["id"], user_id=b_id).status_code == 422
    assert client.get(f"/api/cart/{b_id}", headers=a).status_code == 404
    owners = rows(engine, "SELECT c.user_id::text AS u FROM carts c")
    assert [o["u"] for o in owners] == [b_id]  # only B has a cart row; A's view created nothing


def test_deleting_a_user_deletes_their_cart_and_nobody_elses(client, engine):
    from tests.helpers import run_sql
    dish = pick(engine)
    a, b = new_user(client), new_user(client)
    add(client, a, dish["id"])
    add(client, b, dish["id"])
    a_id = client.get("/api/me", headers=a).json()["id"]
    run_sql(engine, "DELETE FROM users WHERE id = :u", u=a_id)
    assert rows(engine, "SELECT count(*) AS n FROM carts")[0]["n"] == 1
    assert rows(engine, "SELECT count(*) AS n FROM cart_items")[0]["n"] == 1
    assert [i["dish_id"] for i in cart(client, b)["items"]] == [dish["id"]]


# --------------------------------------------------------------- concurrency
def run_requests(test_url, user_ids_and_requests):
    """Fire service calls at the same moment, each in its own database session, as parallel requests would."""
    ctx = Context(speed_kmh=20.0, enforce_hours=False, now=datetime.now(IST))

    async def main():
        engine = make_async_engine(test_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def one(user_id, request):
            async with sessions() as session:
                user = await session.get(User, user_id)
                try:
                    await add_to_cart(session, user, ctx, request)
                    await session.commit()
                    return "ok"
                except CommerceError as exc:
                    await session.rollback()
                    return exc.code
        try:
            return await asyncio.gather(*(one(u, r) for u, r in user_ids_and_requests))
        finally:
            await engine.dispose()
    return asyncio.run(main())


def my_id(client, headers):
    import uuid
    return uuid.UUID(client.get("/api/me", headers=headers).json()["id"])


def test_parallel_adds_by_one_user_never_lose_an_update(client, engine, test_url):
    dish = pick(engine)
    h = new_user(client, budget=1_000_000)  # a brand-new user: the cart row does not exist yet either
    uid = my_id(client, h)
    results = run_requests(test_url, [(uid, AddToCartRequest(dish_id=dish["id"]))] * 10)
    assert results == ["ok"] * 10
    view = cart(client, h)
    assert [i["quantity"] for i in view["items"]] == [10] and view["version"] == 10


def test_parallel_adds_cannot_jointly_break_the_budget(client, engine, test_url):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=2 * p)  # room for exactly two
    results = run_requests(test_url, [(my_id(client, h), AddToCartRequest(dish_id=dish["id"]))] * 6)
    assert sorted(results) == ["OVER_BUDGET"] * 4 + ["ok"] * 2
    view = cart(client, h)
    assert view["total"] == 2 * p and view["issues"] == []


def test_different_users_do_not_block_or_affect_each_other(client, engine, test_url):
    dish = pick(engine)
    users = [new_user(client, budget=1_000_000) for _ in range(4)]
    results = run_requests(test_url, [(my_id(client, h), AddToCartRequest(dish_id=dish["id"], quantity=i + 1)) for i, h in enumerate(users)])
    assert results == ["ok"] * 4
    assert [cart(client, h)["items"][0]["quantity"] for h in users] == [1, 2, 3, 4]
