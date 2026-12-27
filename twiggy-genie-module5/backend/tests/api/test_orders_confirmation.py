import hashlib
from datetime import datetime, timedelta

import pytest

from app.services import cart as cart_service
from tests.helpers import EVAL, at, bearer, code, fill, new_user, pick, place, preview, rows, run_sql, same_restaurant_pair


@pytest.fixture
def clock():
    return [at(12)]


@pytest.fixture
def api(client_factory, clock):
    return client_factory(clock=lambda: clock[0])


@pytest.fixture
def setup(api, engine):
    """A user with dishes a x2 and b in the cart (same restaurant), plus c (same restaurant) and `other` (elsewhere)."""
    pair = same_restaurant_pair(engine, "true", "true")
    c = rows(engine, "SELECT id FROM dishes WHERE restaurant_id = :r AND id NOT IN (:a, :b) ORDER BY id LIMIT 1",
             r=pair["restaurant_id"], a=pair["a"], b=pair["b"])[0]["id"]
    other = pick(engine, f"d.restaurant_id <> '{pair['restaurant_id']}'")["id"]
    h = new_user(api)
    fill(api, h, (pair["a"], 2), (pair["b"], 1))
    return {"h": h, "a": pair["a"], "b": pair["b"], "c": c, "other": other, "total": 2 * pair["a_price"] + pair["b_price"]}


def orders(engine):
    return rows(engine, "SELECT * FROM orders")


def live_cart(api, h):
    return api.get("/api/cart", headers=h).json()


# --------------------------------------------------------------------- preview
def test_preview_returns_a_confirmation_without_touching_the_cart(api, engine, setup, clock):
    h = setup["h"]
    before = live_cart(api, h)
    response = preview(api, h)
    assert response.status_code == 200
    body = response.json()
    assert body["confirmation_id"].startswith("cf_") and body["total"] == setup["total"] == before["total"]
    assert datetime.fromisoformat(body["expires_at"]) == clock[0] + timedelta(seconds=300)
    assert body["delivery_address"].startswith("Simulated address") and body["requires_second_confirmation"] is False
    assert body["eta_minutes"] == before["eta_minutes"] and body["cart"]["items"] == before["items"]
    assert live_cart(api, h) == before  # same version: previewing is not a change
    assert orders(engine) == []


def test_only_the_hash_of_a_confirmation_id_is_stored(api, engine, setup):
    cid = preview(api, setup["h"]).json()["confirmation_id"]
    stored = rows(engine, "SELECT id_hash FROM confirmations")
    assert [r["id_hash"] for r in stored] == [hashlib.sha256(cid.encode()).hexdigest()]
    assert rows(engine, "SELECT count(*) AS n FROM confirmations WHERE id_hash = :c", c=cid)[0]["n"] == 0


def test_preview_of_an_empty_cart_is_refused(api):
    assert code(preview(api, new_user(api))) == "EMPTY_CART"


def test_each_preview_gets_a_fresh_id_and_replaces_the_previous_one(api, setup, engine):
    first = preview(api, setup["h"]).json()["confirmation_id"]
    second = preview(api, setup["h"]).json()["confirmation_id"]
    assert first != second
    assert code(place(api, setup["h"], first)) == "CONFIRMATION_SUPERSEDED"
    assert rows(engine, "SELECT count(*) AS n FROM confirmations WHERE invalidated_at IS NULL AND used_at IS NULL")[0]["n"] == 1
    assert place(api, setup["h"], second).status_code == 201


# ----------------------------------------------------------------------- place
def test_place_creates_the_order_empties_the_cart_and_uses_the_confirmation(api, engine, setup, clock):
    h = setup["h"]
    p = preview(api, h).json()
    response = place(api, h, p["confirmation_id"])
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "PLACED" and body["total"] == p["total"] == setup["total"] and body["eta_minutes"] == p["eta_minutes"]
    (order,) = orders(engine)
    assert str(order["id"]) == body["order_id"] and order["placed_at"] == clock[0] and order["delivery_address"] == p["delivery_address"]
    items = rows(engine, "SELECT dish_id, quantity, unit_price FROM order_items ORDER BY dish_id")
    assert {(i["dish_id"], i["quantity"]) for i in items} == {(setup["a"], 2), (setup["b"], 1)}
    assert sum(i["quantity"] * i["unit_price"] for i in items) == setup["total"]
    cart = live_cart(api, h)
    assert cart["items"] == [] and cart["restaurant_id"] is None
    assert rows(engine, "SELECT used_at FROM confirmations")[0]["used_at"] == clock[0]


def test_the_order_keeps_the_prices_it_was_placed_at(api, engine, setup):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    order_id = place(api, h, cid).json()["order_id"]
    run_sql(engine, "UPDATE dishes SET price = price + 100 WHERE id = :d", d=setup["a"])
    try:
        track = api.get(f"/api/orders/{order_id}", headers=h).json()
        assert track["total"] == setup["total"]
    finally:
        run_sql(engine, "UPDATE dishes SET price = price - 100 WHERE id = :d", d=setup["a"])


@pytest.mark.parametrize("bad", ["", "cf_does_not_exist_at_all", "nonsense-nonsense", "cf_" + "a" * 43])
def test_unknown_confirmation_ids_are_not_found(api, setup, engine, bad):
    response = place(api, setup["h"], bad) if len(bad) >= 8 else api.post("/api/orders", headers=setup["h"], json={"confirmation_id": bad})
    assert response.status_code in (404, 422) and orders(engine) == []
    if response.status_code == 404:
        assert code(response) == "NOT_FOUND"


def test_a_confirmation_id_is_matched_exactly(api, setup, engine):
    cid = preview(api, setup["h"]).json()["confirmation_id"]
    for altered in (cid.upper(), cid + "x", cid[:-1], " " + cid):
        assert code(place(api, setup["h"], altered)) == "NOT_FOUND"
    assert orders(engine) == []
    assert place(api, setup["h"], cid).status_code == 201  # the genuine id still works


def test_replay_is_refused_and_creates_no_second_order(api, engine, setup):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    first = place(api, h, cid).json()
    again = place(api, h, cid)
    assert again.status_code == 409 and code(again) == "CONFIRMATION_USED"
    assert again.json()["detail"]["order_id"] == first["order_id"] and len(orders(engine)) == 1
    fill(api, h, (setup["a"], 2), (setup["b"], 1))  # the same cart again: the old confirmation is still dead
    assert code(place(api, h, cid)) == "CONFIRMATION_USED" and len(orders(engine)) == 1


def test_after_placing_a_new_preview_is_needed_for_the_next_order(api, setup):
    h = setup["h"]
    place(api, h, preview(api, h).json()["confirmation_id"])
    assert code(preview(api, h)) == "EMPTY_CART"


# ---------------------------------------------------------------------- expiry
@pytest.mark.parametrize("seconds, expected", [(0, 201), (1, 201), (299, 201), (300, 409), (301, 409), (86400, 409)])
def test_confirmation_expiry_boundary(api, engine, setup, clock, seconds, expected):
    cid = preview(api, setup["h"]).json()["confirmation_id"]
    clock[0] += timedelta(seconds=seconds)
    response = place(api, setup["h"], cid)
    assert response.status_code == expected
    if expected == 409:
        assert code(response) == "CONFIRMATION_EXPIRED" and orders(engine) == []
        assert rows(engine, "SELECT used_at FROM confirmations")[0]["used_at"] is None


def test_an_expired_confirmation_can_be_replaced_by_a_fresh_preview(api, setup, clock):
    h = setup["h"]
    old = preview(api, h).json()["confirmation_id"]
    clock[0] += timedelta(seconds=400)
    assert code(place(api, h, old)) == "CONFIRMATION_EXPIRED"
    assert place(api, h, preview(api, h).json()["confirmation_id"]).status_code == 201


def test_the_lifetime_is_configurable(client_factory, engine, clock):
    api = client_factory(clock=lambda: clock[0], confirmation_ttl_seconds=10)
    pair = same_restaurant_pair(engine, "true", "true")
    h = new_user(api)
    fill(api, h, (pair["a"], 1))
    cid = preview(api, h).json()["confirmation_id"]
    clock[0] += timedelta(seconds=10)
    assert code(place(api, h, cid)) == "CONFIRMATION_EXPIRED"


# ------------------------------------------------------------ modified carts
CHANGES = {
    "another dish added": lambda c, h, x: c.post("/api/cart/items", headers=h, json={"dish_id": x["c"]}),
    "quantity increased": lambda c, h, x: c.put(f"/api/cart/items/{x['a']}", headers=h, json={"quantity": 3}),
    "quantity decreased": lambda c, h, x: c.put(f"/api/cart/items/{x['a']}", headers=h, json={"quantity": 1}),
    "a dish removed": lambda c, h, x: c.delete(f"/api/cart/items/{x['b']}", headers=h),
    "a dish swapped": lambda c, h, x: c.post("/api/cart/items", headers=h, json={"dish_id": x["c"], "replace_dish_id": x["a"]}),
    "cart replaced by another restaurant": lambda c, h, x: c.post("/api/cart/items", headers=h, json={"dish_id": x["other"], "replace_cart": True}),
    "cart cleared": lambda c, h, x: c.delete("/api/cart", headers=h),
    "restriction added to the cart": lambda c, h, x: c.post("/api/cart/items", headers=h, json={"dish_id": x["a"], "mode": "set", "quantity": 2, "exclude_allergens": ["shellfish"]}),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_any_cart_change_after_the_preview_voids_it(api, engine, setup, change):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    assert CHANGES[change](api, h, setup).status_code == 200
    response = place(api, h, cid)
    assert response.status_code == 409 and code(response) == "CART_CHANGED"
    assert orders(engine) == [] and rows(engine, "SELECT used_at FROM confirmations")[0]["used_at"] is None
    if live_cart(api, h)["items"]:  # a fresh preview of the new cart works
        assert place(api, h, preview(api, h).json()["confirmation_id"]).status_code == 201


def test_a_change_that_changes_nothing_does_not_void_the_preview(api, setup):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    api.put(f"/api/cart/items/{setup['a']}", headers=h, json={"quantity": 2})  # already 2
    api.delete("/api/cart/items/D9999", headers=h)                             # not in the cart
    assert place(api, h, cid).status_code == 201


PROFILE_CHANGES = [{"address": "7 New Street, Somewhere"}, {"budget": 6000}, {"allergens": ["soy"]}, {"diet": "veg"}, "move"]


@pytest.mark.parametrize("change", PROFILE_CHANGES, ids=lambda c: str(c))
def test_a_profile_change_after_the_preview_voids_it(client_factory, engine, clock, change):
    api = client_factory(clock=lambda: clock[0])
    dish = pick(engine, "d.veg_type = 'veg' AND cardinality(d.allergens) = 0")
    h = new_user(api)
    fill(api, h, (dish["id"], 2))
    cid = preview(api, h).json()["confirmation_id"]
    if change == "move":
        me = api.get("/api/me", headers=h).json()
        change = {"lat": me["lat"] + 0.002, "lng": me["lng"] + 0.002}
    assert api.patch("/api/me", headers=h, json=change).status_code == 200
    response = place(api, h, cid)
    assert response.status_code == 409 and code(response) == "CART_CHANGED" and orders(engine) == []


# --------------------------------------------- rules are re-checked when placing
def test_a_restaurant_that_closes_after_the_preview_blocks_the_order(api, engine, setup):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    rid = rows(engine, "SELECT restaurant_id FROM dishes WHERE id = :d", d=setup["a"])[0]["restaurant_id"]
    run_sql(engine, "UPDATE restaurants SET is_open = false WHERE id = :r", r=rid)
    try:
        assert code(place(api, h, cid)) == "RESTAURANT_CLOSED" and orders(engine) == []
    finally:
        run_sql(engine, "UPDATE restaurants SET is_open = true WHERE id = :r", r=rid)
    assert place(api, h, cid).status_code == 201  # reopened: the same preview is still good


@pytest.mark.parametrize("patch, dish_where, expected", [
    ({"allergens": ["peanut"]}, "'peanut' = ANY(d.allergens)", "ALLERGEN_CONFLICT"),
    ({"diet": "jain"}, "d.veg_type = 'veg' AND NOT d.jain_friendly", "DIET_CONFLICT"),
    ({"city": "Delhi"}, "true", "OUT_OF_DELIVERY_AREA"),
])
def test_a_profile_change_that_breaks_a_rule_is_reported_as_that_rule(api, engine, patch, dish_where, expected):
    dish = pick(engine, dish_where)
    h = new_user(api)
    fill(api, h, (dish["id"], 1))
    cid = preview(api, h).json()["confirmation_id"]
    api.patch("/api/me", headers=h, json=patch)
    assert code(place(api, h, cid)) == expected and orders(engine) == []


def test_lowering_the_budget_below_the_total_blocks_the_order_but_raising_it_only_voids_the_preview(api, engine, setup):
    h, total = setup["h"], setup["total"]
    cid = preview(api, h).json()["confirmation_id"]
    api.patch("/api/me", headers=h, json={"budget": total - 1})
    response = place(api, h, cid)
    assert code(response) == "OVER_BUDGET" and response.json()["detail"]["would_be_total"] == total and orders(engine) == []
    assert code(preview(api, h)) == "OVER_BUDGET"
    api.patch("/api/me", headers=h, json={"budget": total})  # exactly enough
    assert place(api, h, preview(api, h).json()["confirmation_id"]).status_code == 201


# ------------------------------------------------------------------- limits
def test_a_total_limit_stated_at_preview_time_is_enforced(api, setup):
    h, total = setup["h"], setup["total"]
    refused = preview(api, h, max_total=total - 1)
    assert code(refused) == "OVER_LIMIT" and refused.json()["detail"]["limit"] == total - 1
    assert preview(api, h, max_total=total).status_code == 200  # exactly the limit is fine


def test_a_delivery_time_limit_is_enforced(api, setup):
    h = setup["h"]
    eta = preview(api, h).json()["eta_minutes"]
    assert code(preview(api, h, max_eta_minutes=eta - 1)) == "ETA_LIMIT"
    assert preview(api, h, max_eta_minutes=eta).status_code == 200


def test_a_request_limit_never_loosens_the_profile_budget(api, setup):
    h, total = setup["h"], setup["total"]
    api.patch("/api/me", headers=h, json={"budget": total - 1})
    assert code(preview(api, h, max_total=10 * total)) == "OVER_BUDGET"


def test_the_limits_are_part_of_the_confirmation(api, engine, setup):
    h = setup["h"]
    cid = preview(api, h, max_total=setup["total"] + 50, max_eta_minutes=500).json()["confirmation_id"]
    stored = rows(engine, "SELECT max_total, max_eta_minutes FROM confirmations")[0]
    assert (stored["max_total"], stored["max_eta_minutes"]) == (setup["total"] + 50, 500)
    assert place(api, h, cid).status_code == 201


@pytest.mark.parametrize("body", [{"max_total": 0}, {"max_total": -5}, {"max_eta_minutes": 0}, {"max_eta_minutes": 5000},
                                  {"max_total": "100"}, {"user_id": "x"}, {"confirmation_id": "x"}])
def test_bad_preview_requests_are_rejected(api, setup, body):
    assert preview(api, setup["h"], **body).status_code == 422


# ----------------------------------------------------------------- isolation
def test_another_users_confirmation_is_not_usable_and_not_disturbed(api, engine, setup):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    thief = new_user(api)
    fill(api, thief, (setup["a"], 2), (setup["b"], 1))  # an identical cart makes the attack as easy as possible
    response = place(api, thief, cid)
    assert response.status_code == 404 and code(response) == "NOT_FOUND" and orders(engine) == []
    assert live_cart(api, thief)["total"] == setup["total"]  # the thief's cart is untouched
    assert place(api, h, cid).status_code == 201             # and the owner's confirmation still works
    assert rows(engine, "SELECT u.email FROM orders o JOIN users u ON u.id = o.user_id") == [{"email": rows(engine, "SELECT email FROM users ORDER BY created_at LIMIT 1")[0]["email"]}]


def test_confirmations_are_per_user_even_when_two_users_preview_at_once(api, setup, engine):
    other = new_user(api)
    fill(api, other, (setup["a"], 1))
    mine, theirs = preview(api, setup["h"]).json()["confirmation_id"], preview(api, other).json()["confirmation_id"]
    assert place(api, setup["h"], mine).status_code == 201 and place(api, other, theirs).status_code == 201  # no cross-invalidation
    assert len(orders(engine)) == 2


def test_the_order_routes_need_a_web_token(api, setup):
    eval_token = api.post("/api/eval/token", json=EVAL).json()["token"]
    for headers in ({}, bearer(eval_token)):
        assert api.post("/api/orders/preview", headers=headers, json={}).status_code == 401
        assert api.post("/api/orders", headers=headers, json={"confirmation_id": "cf_xxxxxxxx"}).status_code == 401


# --------------------------------------------------------------- atomicity
def test_a_failure_while_placing_leaves_nothing_behind(api, engine, setup, monkeypatch):
    h = setup["h"]
    cid = preview(api, h).json()["confirmation_id"]
    before = live_cart(api, h)

    async def boom(*args, **kwargs):
        raise RuntimeError("simulated crash after the order was written")

    monkeypatch.setattr(cart_service, "write_cart", boom)
    with pytest.raises(RuntimeError):
        place(api, h, cid)
    assert orders(engine) == [] and rows(engine, "SELECT count(*) AS n FROM order_items")[0]["n"] == 0
    assert rows(engine, "SELECT used_at FROM confirmations")[0]["used_at"] is None
    assert live_cart(api, h) == before
    monkeypatch.undo()
    assert place(api, h, cid).status_code == 201  # nothing was burned: the same confirmation works now
