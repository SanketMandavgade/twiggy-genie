"""Simultaneous requests, each in its own database session, as parallel HTTP requests would be."""
import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import make_async_engine
from app.errors import CommerceError
from app.models import User
from app.schemas_commerce import AddToCartRequest
from app.services import cart as cart_service
from app.services import orders as order_service
from app.services.catalog import Context
from tests.helpers import at, find_total, fill, new_user, pick, preview, rows

CTX = Context(speed_kmh=20.0, enforce_hours=False, now=at(12))


def run_parallel(test_url, jobs):
    """jobs: list of (user_id, async function(session, user) -> result). Returns results or error codes."""
    async def main():
        engine = make_async_engine(test_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def one(user_id, job):
            async with sessions() as session:
                user = await session.get(User, user_id)
                try:
                    result = await job(session, user)
                    await session.commit()
                    return result
                except CommerceError as exc:
                    await session.rollback()
                    return exc.code
        try:
            return await asyncio.gather(*(one(u, j) for u, j in jobs))
        finally:
            await engine.dispose()
    return asyncio.run(main())


def uid(client, headers):
    import uuid
    return uuid.UUID(client.get("/api/me", headers=headers).json()["id"])


def place_job(confirmation_id, token=None):
    async def job(session, user):
        return (await order_service.place_order(session, user, CTX, confirmation_id, token))["status"]
    return job


def test_many_simultaneous_placements_of_one_confirmation_make_exactly_one_order(client, engine, test_url):
    h = new_user(client)
    fill(client, h, (pick(engine)["id"], 3))
    cid = preview(client, h).json()["confirmation_id"]
    results = run_parallel(test_url, [(uid(client, h), place_job(cid))] * 10)
    assert sorted(results) == ["CONFIRMATION_USED"] * 9 + ["PLACED"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 1
    assert rows(engine, "SELECT count(*) AS n FROM order_items")[0]["n"] == 1
    assert client.get("/api/cart", headers=h).json()["items"] == []


def test_simultaneous_second_stage_calls_also_make_exactly_one_order(client, engine, test_url):
    h = new_user(client)
    fill(client, h, *find_total(engine, 2001))
    cid = preview(client, h).json()["confirmation_id"]
    token = client.post("/api/orders", headers=h, json={"confirmation_id": cid}).json()["second_confirmation_token"]
    results = run_parallel(test_url, [(uid(client, h), place_job(cid, token))] * 8)
    assert sorted(results) == ["CONFIRMATION_USED"] * 7 + ["PLACED"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 1


def test_placing_while_the_cart_is_being_changed_is_all_or_nothing(client, engine, test_url):
    """Either the order is placed with the previewed cart, or the placement is refused and nothing is ordered."""
    for _ in range(3):
        h = new_user(client)
        dish = pick(engine)["id"]
        fill(client, h, (dish, 2))
        cid = preview(client, h).json()["confirmation_id"]

        async def add_one(session, user):
            await cart_service.add_to_cart(session, user, CTX, AddToCartRequest(dish_id=dish))
            return "added"

        placed, added = run_parallel(test_url, [(uid(client, h), place_job(cid)), (uid(client, h), add_one)])
        mine = client.get("/api/orders", headers=h).json()
        if placed == "PLACED":    # the order went first: it holds exactly the previewed 2, the extra portion is a new cart
            assert [sum(i["quantity"] for i in o["items"]) for o in mine] == [2]
            assert client.get("/api/cart", headers=h).json()["items"][0]["quantity"] == 1
        else:                     # the add went first: the preview is void and nothing was ordered
            assert placed == "CART_CHANGED" and mine == []
            assert client.get("/api/cart", headers=h).json()["items"][0]["quantity"] == 3
        assert added == "added"


def test_different_users_place_at_the_same_time_without_interfering(client, engine, test_url):
    users = [new_user(client) for _ in range(4)]
    jobs = []
    for i, h in enumerate(users):
        fill(client, h, (pick(engine, skip=i)["id"], 1))
        jobs.append((uid(client, h), place_job(preview(client, h).json()["confirmation_id"])))
    assert run_parallel(test_url, jobs) == ["PLACED"] * 4
    assert rows(engine, "SELECT count(DISTINCT user_id) AS n FROM orders")[0]["n"] == 4


def test_simultaneous_cancellations_agree(client, engine, test_url):
    h = new_user(client)
    fill(client, h, (pick(engine)["id"], 1))
    order_id = client.post("/api/orders", headers=h, json={"confirmation_id": preview(client, h).json()["confirmation_id"]}).json()["order_id"]
    import uuid

    async def cancel_job(session, user):
        return (await order_service.cancel_order(session, user, CTX, uuid.UUID(order_id)))["status"]

    assert run_parallel(test_url, [(uid(client, h), cancel_job)] * 6) == ["CANCELLED"] * 6
    assert rows(engine, "SELECT count(*) AS n FROM orders WHERE cancelled_at IS NOT NULL")[0]["n"] == 1
