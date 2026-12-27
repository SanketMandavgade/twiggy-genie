import uuid
from datetime import timedelta

import pytest

from tests.helpers import EVAL, at, bearer, code, fill, new_user, pick, place, preview, rows


@pytest.fixture
def clock():
    return [at(12)]


@pytest.fixture
def api(client_factory, clock):
    return client_factory(clock=lambda: clock[0])


@pytest.fixture
def dish(engine):
    return pick(engine)["id"]


def order_now(api, h, dish, quantity=1):
    """Place an order at the current (fake) time and return its id."""
    fill(api, h, (dish, quantity))
    response = place(api, h, preview(api, h).json()["confirmation_id"])
    assert response.status_code == 201, response.text
    return response.json()["order_id"]


def track(api, h, order_id):
    response = api.get(f"/api/orders/{order_id}", headers=h)
    assert response.status_code == 200, response.text
    return response.json()


def cancel(api, h, order_id):
    return api.post(f"/api/orders/{order_id}/cancel", headers=h)


def times(engine, order_id):
    r = rows(engine, "SELECT prep_minutes, eta_minutes FROM orders WHERE id = :i", i=order_id)[0]
    return r["prep_minutes"], r["eta_minutes"]


# ------------------------------------------------------------------ lifecycle
def test_a_new_order_is_placed_and_walks_through_every_status(api, engine, dish, clock):
    h = new_user(api)
    oid = order_now(api, h, dish)
    prep, eta = times(engine, oid)
    steps = [(0, "PLACED"), (59, "PLACED"), (60, "ACCEPTED"), (179, "ACCEPTED"), (180, "PREPARING"),
             (prep * 60 - 1, "PREPARING"), (prep * 60, "OUT_FOR_DELIVERY"), (eta * 60 - 1, "OUT_FOR_DELIVERY"),
             (eta * 60, "DELIVERED"), (eta * 60 + 3600, "DELIVERED")]
    start = clock[0]
    for seconds, expected in steps:
        clock[0] = start + timedelta(seconds=seconds)
        assert track(api, h, oid)["status"] == expected, seconds


def test_tracking_shows_the_timeline_and_what_has_been_reached(api, engine, dish, clock):
    h = new_user(api)
    oid = order_now(api, h, dish)
    prep, eta = times(engine, oid)
    start = clock[0]
    clock[0] = start + timedelta(minutes=5)
    view = track(api, h, oid)
    assert [s["status"] for s in view["timeline"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert [s["reached"] for s in view["timeline"]] == [True, True, True, prep <= 5, eta <= 5]
    assert view["timeline"][0]["at"] == start.isoformat() and view["eta_minutes"] == eta
    assert view["items"] and view["total"] == sum(i["line_total"] for i in view["items"])


def test_the_simulator_speed_is_configurable(client_factory, engine, dish, clock):
    api = client_factory(clock=lambda: clock[0], order_sim_speed=60)  # one real second counts as one minute
    h = new_user(api)
    oid = order_now(api, h, dish)
    prep, eta = times(engine, oid)
    for seconds, expected in [(0, "PLACED"), (1, "ACCEPTED"), (3, "PREPARING"), (prep, "OUT_FOR_DELIVERY"), (eta, "DELIVERED")]:
        clock[0] = at(12) + timedelta(seconds=seconds)
        assert track(api, h, oid)["status"] == expected


def test_the_order_list_shows_own_orders_newest_first_with_current_status(api, engine, clock):
    h = new_user(api)
    first = order_now(api, h, pick(engine)["id"])
    clock[0] += timedelta(minutes=2)
    second = order_now(api, h, pick(engine, skip=1)["id"])
    listed = api.get("/api/orders", headers=h).json()
    assert [o["order_id"] for o in listed] == [second, first]
    assert [o["status"] for o in listed] == ["PLACED", "ACCEPTED"]
    assert api.get("/api/orders", headers=h, params={"limit": 1}).json()[0]["order_id"] == second
    assert api.get("/api/orders", headers=h, params={"limit": 0}).status_code == 422


# --------------------------------------------------------------- cancellation
@pytest.mark.parametrize("seconds, allowed", [(0, True), (59, True), (60, True), (179, True), (180, False), (600, False)])
def test_cancellation_is_allowed_only_in_the_first_three_minutes(api, engine, dish, clock, seconds, allowed):
    h = new_user(api)
    oid = order_now(api, h, dish)
    clock[0] += timedelta(seconds=seconds)
    response = cancel(api, h, oid)
    if allowed:
        assert response.status_code == 200 and response.json()["status"] == "CANCELLED"
        assert track(api, h, oid)["status"] == "CANCELLED"
    else:
        assert response.status_code == 409 and code(response) == "NOT_CANCELLABLE"
        assert response.json()["detail"]["status_now"] in {"PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"}
        assert track(api, h, oid)["status"] != "CANCELLED"
        assert rows(engine, "SELECT cancelled_at FROM orders WHERE id = :i", i=oid)[0]["cancelled_at"] is None


@pytest.mark.parametrize("stage", ["PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"])
def test_a_started_order_cannot_be_cancelled(api, engine, dish, clock, stage):
    h = new_user(api)
    oid = order_now(api, h, dish)
    prep, eta = times(engine, oid)
    clock[0] += timedelta(seconds={"PREPARING": 180, "OUT_FOR_DELIVERY": prep * 60, "DELIVERED": eta * 60}[stage])
    refused = cancel(api, h, oid)
    assert code(refused) == "NOT_CANCELLABLE" and refused.json()["detail"]["status_now"] == stage


def test_cancelling_records_when_and_stops_the_lifecycle_for_good(api, engine, dish, clock):
    h = new_user(api)
    oid = order_now(api, h, dish)
    prep, eta = times(engine, oid)
    clock[0] += timedelta(seconds=90)
    done = cancel(api, h, oid).json()
    assert done["status"] == "CANCELLED" and done["cancelled_at"] == clock[0].isoformat() and done["cancellable"] is False
    assert [s["reached"] for s in done["timeline"]] == [True, True, False, False, False]  # stopped where it was cancelled
    clock[0] += timedelta(minutes=eta + 60)  # long after it would have been delivered
    assert track(api, h, oid)["status"] == "CANCELLED"


def test_cancelling_twice_is_harmless_and_keeps_the_first_time(api, dish, clock):
    h = new_user(api)
    oid = order_now(api, h, dish)
    first = cancel(api, h, oid).json()
    clock[0] += timedelta(minutes=30)  # even after the window has closed, the repeat just reports the cancellation
    again = cancel(api, h, oid)
    assert again.status_code == 200 and again.json()["cancelled_at"] == first["cancelled_at"]


def test_cancelling_does_not_bring_the_cart_back(api, dish):
    h = new_user(api)
    oid = order_now(api, h, dish)
    cancel(api, h, oid)
    assert api.get("/api/cart", headers=h).json()["items"] == []


def test_a_cancelled_order_stays_in_the_history(api, dish):
    h = new_user(api)
    oid = order_now(api, h, dish)
    cancel(api, h, oid)
    assert [(o["order_id"], o["status"]) for o in api.get("/api/orders", headers=h).json()] == [(oid, "CANCELLED")]


# ----------------------------------------------------------------- isolation
def test_other_users_cannot_see_track_or_cancel_an_order(api, engine, dish):
    owner, stranger = new_user(api), new_user(api)
    oid = order_now(api, owner, dish)
    missing = str(uuid.uuid4())
    for call in (lambda i: api.get(f"/api/orders/{i}", headers=stranger), lambda i: api.post(f"/api/orders/{i}/cancel", headers=stranger)):
        theirs, nothing = call(oid), call(missing)
        assert theirs.status_code == nothing.status_code == 404
        assert theirs.json() == nothing.json()  # no hint that the order exists
    assert api.get("/api/orders", headers=stranger).json() == []
    assert track(api, owner, oid)["status"] == "PLACED"  # the stranger's attempts changed nothing
    assert rows(engine, "SELECT cancelled_at FROM orders")[0]["cancelled_at"] is None


def test_each_user_sees_only_their_own_orders(api, engine):
    a, b = new_user(api), new_user(api)
    oa, ob = order_now(api, a, pick(engine)["id"]), order_now(api, b, pick(engine, skip=1)["id"])
    assert [o["order_id"] for o in api.get("/api/orders", headers=a).json()] == [oa]
    assert [o["order_id"] for o in api.get("/api/orders", headers=b).json()] == [ob]


def test_malformed_order_ids_are_rejected(api):
    h = new_user(api)
    assert api.get("/api/orders/not-a-uuid", headers=h).status_code == 422
    assert api.post("/api/orders/123/cancel", headers=h).status_code == 422
    assert api.get(f"/api/orders/{uuid.uuid4()}", headers=h).status_code == 404


def test_order_routes_need_a_web_token(api, dish):
    h = new_user(api)
    oid = order_now(api, h, dish)
    eval_token = api.post("/api/eval/token", json=EVAL).json()["token"]
    for headers in ({}, bearer(eval_token)):
        assert api.get("/api/orders", headers=headers).status_code == 401
        assert api.get(f"/api/orders/{oid}", headers=headers).status_code == 401
        assert api.post(f"/api/orders/{oid}/cancel", headers=headers).status_code == 401
