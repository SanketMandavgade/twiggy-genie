"""Orders above ₹2,000 need a second confirmation; the profile budget stays a hard limit throughout."""
import hashlib
from datetime import timedelta

import pytest

from tests.helpers import at, code, fill, find_total, new_user, place, preview, rows


@pytest.fixture
def clock():
    return [at(12)]


@pytest.fixture
def api(client_factory, clock):
    return client_factory(clock=lambda: clock[0])


def orders(engine):
    return rows(engine, "SELECT * FROM orders")


def user_with_cart(api, engine, total, budget=5000):
    h = new_user(api, budget=budget)  # nonveg, no allergens: may order any dish
    fill(api, h, *find_total(engine, total))
    assert api.get("/api/cart", headers=h).json()["total"] == total
    return h


def stage_one(api, h):
    """Preview, then the first place_order call. Returns (confirmation_id, second token)."""
    cid = preview(api, h).json()["confirmation_id"]
    first = place(api, h, cid)
    assert first.status_code == 200 and first.json()["status"] == "SECOND_CONFIRMATION_REQUIRED", first.text
    return cid, first.json()["second_confirmation_token"]


# ---------------------------------------------------------------- the threshold
@pytest.mark.parametrize("total", [1999, 2000])
def test_orders_up_to_2000_need_only_one_confirmation(api, engine, total):
    h = user_with_cart(api, engine, total)
    p = preview(api, h).json()
    assert p["requires_second_confirmation"] is False
    response = place(api, h, p["confirmation_id"])
    assert response.status_code == 201 and response.json()["status"] == "PLACED" and len(orders(engine)) == 1


@pytest.mark.parametrize("total", [2001, 2002, 2400])
def test_orders_above_2000_do_not_complete_on_the_first_call(api, engine, total):
    h = user_with_cart(api, engine, total)
    p = preview(api, h).json()
    assert p["requires_second_confirmation"] is True
    first = place(api, h, p["confirmation_id"])
    body = first.json()
    assert first.status_code == 200 and body["status"] == "SECOND_CONFIRMATION_REQUIRED" and body["total"] == total
    assert body["order_id"] is None and body["second_confirmation_token"].startswith("sc_") and "2000" in body["message"]
    assert orders(engine) == [] and api.get("/api/cart", headers=h).json()["total"] == total  # nothing ordered, cart intact
    assert rows(engine, "SELECT used_at FROM confirmations")[0]["used_at"] is None  # the preview id is still unspent


def test_the_second_call_with_the_token_places_the_order(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    done = place(api, h, cid, token)
    assert done.status_code == 201 and done.json()["status"] == "PLACED" and done.json()["total"] == 2001
    assert len(orders(engine)) == 1 and api.get("/api/cart", headers=h).json()["items"] == []


def test_the_token_is_stored_only_as_a_hash(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    assert rows(engine, "SELECT second_token_hash FROM confirmations")[0]["second_token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert rows(engine, "SELECT count(*) AS n FROM confirmations WHERE second_token_hash = :t", t=token)[0]["n"] == 0


# ---------------------------------------------------- the token alone is not enough
def test_a_wrong_token_is_refused_and_does_not_burn_the_real_one(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    for wrong in ("sc_" + "x" * 43, token + "x", token[:-1], token.upper(), "cf_" + token[3:]):
        assert code(place(api, h, cid, wrong)) == "SECOND_TOKEN_INVALID"
    assert orders(engine) == []
    assert place(api, h, cid, token).status_code == 201


def test_a_token_that_was_never_issued_is_refused(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid = preview(api, h).json()["confirmation_id"]  # skipped the first stage entirely
    assert code(place(api, h, cid, "sc_made_up_by_the_caller")) == "SECOND_TOKEN_INVALID" and orders(engine) == []


def test_asking_again_issues_a_new_token_and_retires_the_old_one(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, old = stage_one(api, h)
    new = place(api, h, cid).json()["second_confirmation_token"]
    assert new != old
    assert code(place(api, h, cid, old)) == "SECOND_TOKEN_INVALID"
    assert place(api, h, cid, new).status_code == 201


def test_a_token_belongs_to_one_confirmation(api, engine):
    h = user_with_cart(api, engine, 2001)
    _, old_token = stage_one(api, h)
    newer = preview(api, h).json()["confirmation_id"]  # a newer preview replaces the old confirmation
    place(api, h, newer)  # its own first stage
    assert code(place(api, h, newer, old_token)) == "SECOND_TOKEN_INVALID"


def test_one_users_token_is_useless_to_another_user(api, engine):
    a, b = user_with_cart(api, engine, 2001), user_with_cart(api, engine, 2001)
    _, token_a = stage_one(api, a)
    cid_b = preview(api, b).json()["confirmation_id"]
    place(api, b, cid_b)  # b's first stage
    assert code(place(api, b, cid_b, token_a)) == "SECOND_TOKEN_INVALID"
    assert orders(engine) == []


def test_the_token_cannot_be_used_without_a_confirmation_id(api, engine):
    h = user_with_cart(api, engine, 2001)
    _, token = stage_one(api, h)
    assert api.post("/api/orders", headers=h, json={"second_confirmation_token": token}).status_code == 422
    assert code(place(api, h, "cf_" + "z" * 43, token)) == "NOT_FOUND" and orders(engine) == []


def test_the_pair_cannot_be_replayed(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    place(api, h, cid, token)
    fill(api, h, *find_total(engine, 2001))
    assert code(place(api, h, cid, token)) == "CONFIRMATION_USED" and len(orders(engine)) == 1


def test_a_token_supplied_for_a_small_order_is_simply_ignored(api, engine):
    h = user_with_cart(api, engine, 2000)
    cid = preview(api, h).json()["confirmation_id"]
    assert place(api, h, cid, "sc_whatever").status_code == 201


# --------------------------------------------------- time and changes in between
def test_the_token_expires_with_the_confirmation(api, engine, clock):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    clock[0] += timedelta(seconds=300)
    assert code(place(api, h, cid, token)) == "CONFIRMATION_EXPIRED" and orders(engine) == []


def test_changing_the_cart_after_the_first_stage_voids_the_token(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    line = api.get("/api/cart", headers=h).json()["items"][0]
    assert api.put(f"/api/cart/items/{line['dish_id']}", headers=h, json={"quantity": line["quantity"] + 1}).status_code == 200
    assert code(place(api, h, cid, token)) == "CART_CHANGED" and orders(engine) == []
    assert preview(api, h).status_code == 200  # a new cart needs a new preview and a new first stage


def test_the_second_confirmation_is_revalidated_like_everything_else(api, engine):
    h = user_with_cart(api, engine, 2001)
    cid, token = stage_one(api, h)
    api.patch("/api/me", headers=h, json={"allergens": ["peanut", "dairy", "gluten", "soy", "egg", "tree_nut", "shellfish"]})
    refused = place(api, h, cid, token)
    assert refused.status_code == 409 and code(refused) != "SECOND_TOKEN_INVALID" and orders(engine) == []


# ----------------------------------------------- the budget is a hard limit
def test_a_total_equal_to_the_budget_above_2000_still_needs_both_stages(api, engine):
    h = user_with_cart(api, engine, 2400, budget=2400)
    p = preview(api, h).json()
    assert p["total"] == 2400 and p["requires_second_confirmation"] is True
    cid, token = stage_one(api, h)
    assert place(api, h, cid, token).status_code == 201


def test_one_rupee_under_the_total_the_budget_blocks_even_a_valid_token(api, engine):
    h = user_with_cart(api, engine, 2400, budget=5000)
    cid, token = stage_one(api, h)  # both confirmations are in order ...
    api.patch("/api/me", headers=h, json={"budget": 2399})  # ... then the budget falls one rupee short
    for attempt in (place(api, h, cid), place(api, h, cid, token)):
        assert attempt.status_code == 409 and code(attempt) == "OVER_BUDGET"
        assert attempt.json()["detail"]["exceeds_high_value_threshold"] is True
    assert orders(engine) == [] and code(preview(api, h)) == "OVER_BUDGET"


def test_the_second_confirmation_can_never_raise_the_budget(api, engine):
    h = user_with_cart(api, engine, 2001, budget=5000)
    api.patch("/api/me", headers=h, json={"budget": 2000})  # budget below the cart total
    response = preview(api, h)
    assert code(response) == "OVER_BUDGET" and response.json()["detail"]["budget"] == 2000
    assert orders(engine) == [] and rows(engine, "SELECT count(*) AS n FROM confirmations")[0]["n"] == 0


def test_high_value_carts_cannot_even_be_built_above_the_budget(api, engine):
    pairs = find_total(engine, 2001)
    h = new_user(api, budget=2000)
    refused = api.post("/api/cart/items", headers=h, json={"dish_id": pairs[0][0], "quantity": 20})
    assert refused.status_code == 409 and code(refused) == "OVER_BUDGET"
