import uuid

import httpx

from tests.helpers import find_total, pick, rows, same_restaurant_pair


def stock(mcp, token, dish_id, quantity=1):
    result = mcp.call(token, "add_to_cart", dish_id=dish_id, quantity=quantity)
    assert not result.is_error, result.text
    return result


def place(mcp, token):
    cid = mcp.call(token, "preview_order")["confirmation_id"]
    return cid, mcp.call(token, "place_order", confirmation_id=cid)


# --------------------------------------------------------------- isolation
def test_two_tokens_two_completely_separate_carts(mcp, engine):
    dish = pick(engine)["id"]
    a, b = mcp.eval_token(), mcp.eval_token()
    stock(mcp, a, dish, 5)
    stock(mcp, b, dish, 1)
    assert mcp.call(a, "view_cart")["items"][0]["quantity"] == 5
    assert mcp.call(b, "view_cart")["items"][0]["quantity"] == 1
    mcp.call(a, "add_to_cart", dish_id=dish, mode="set", quantity=0)
    assert mcp.call(b, "view_cart")["items"][0]["quantity"] == 1  # A emptying hers did not touch B's


def test_a_user_cannot_place_or_replay_anothers_confirmation(mcp, engine):
    dish = pick(engine)["id"]
    owner, thief = mcp.eval_token(), mcp.eval_token()
    stock(mcp, owner, dish)
    stock(mcp, thief, dish)  # an identical cart makes the theft as easy as possible
    cid = mcp.call(owner, "preview_order")["confirmation_id"]
    stolen = mcp.call(thief, "place_order", confirmation_id=cid)
    assert stolen.is_error and stolen.code == "NOT_FOUND"
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0
    assert mcp.call(owner, "place_order", confirmation_id=cid)["status"] == "PLACED"  # the owner's still works


def test_a_users_second_confirmation_token_is_useless_to_another(mcp, engine):
    a, b = mcp.eval_token(budget=5000), mcp.eval_token(budget=5000)
    for token in (a, b):
        for dish, qty in find_total(engine, 2400):
            stock(mcp, token, dish, qty)
    cid_a = mcp.call(a, "preview_order")["confirmation_id"]
    token_a = mcp.call(a, "place_order", confirmation_id=cid_a)["second_confirmation_token"]
    cid_b = mcp.call(b, "preview_order")["confirmation_id"]
    mcp.call(b, "place_order", confirmation_id=cid_b)
    assert mcp.call(b, "place_order", confirmation_id=cid_b, second_confirmation_token=token_a).code == "SECOND_TOKEN_INVALID"
    assert mcp.call(b, "place_order", confirmation_id=cid_a, second_confirmation_token=token_a).code == "NOT_FOUND"


def test_orders_are_invisible_to_other_users(mcp, engine):
    owner, stranger = mcp.eval_token(), mcp.eval_token()
    stock(mcp, owner, pick(engine)["id"])
    _, placed = place(mcp, owner)
    oid, missing = placed["order_id"], str(uuid.uuid4())
    for tool in ("track_order", "cancel_order"):
        theirs, nothing = mcp.call(stranger, tool, order_id=oid), mcp.call(stranger, tool, order_id=missing)
        assert theirs.is_error and theirs.code == nothing.code == "NOT_FOUND"
        assert theirs.text.replace(oid, "X") == nothing.text.replace(missing, "X")  # no hint that the order exists
    assert mcp.call(owner, "track_order", order_id=oid)["status"] == "PLACED"  # untouched by the attempts


def test_users_are_judged_by_their_own_profile_on_the_same_server(mcp, engine):
    plain = pick(engine, "d.veg_type = 'veg' AND NOT d.jain_friendly")["id"]
    jain, veg = mcp.eval_token(diet="jain"), mcp.eval_token(diet="veg")
    assert mcp.call(jain, "add_to_cart", dish_id=plain).code == "DIET_CONFLICT"
    assert not mcp.call(veg, "add_to_cart", dish_id=plain).is_error
    assert mcp.call(jain, "view_cart")["items"] == []


def test_the_token_decides_the_user_not_anything_in_the_request(mcp, engine):
    token = mcp.eval_token(diet="nonveg")
    other = mcp.eval_token(diet="nonveg")
    stock(mcp, other, pick(engine)["id"])
    other_id = rows(engine, "SELECT id::text FROM users ORDER BY created_at DESC LIMIT 1")[0]["id"]
    assert mcp.call(token, "view_cart", user_id=other_id).is_error  # no such parameter exists
    assert mcp.call(token, "view_cart")["items"] == []


def test_each_token_acts_only_on_its_own_database_rows(mcp, engine):
    tokens = [mcp.eval_token() for _ in range(3)]
    for i, token in enumerate(tokens):
        stock(mcp, token, pick(engine, skip=i)["id"], i + 1)
    carts = rows(engine, "SELECT user_id, count(*) AS lines, sum(quantity) AS qty FROM cart_items GROUP BY user_id ORDER BY qty")
    assert [c["qty"] for c in carts] == [1, 2, 3] and len({c["user_id"] for c in carts}) == 3


# ---------------------------------------------- REST and MCP are one system
def test_rest_and_mcp_see_the_same_account(mcp, engine):
    web = mcp.web_user("same@example.com", diet="veg", allergens=["peanut"])
    token = mcp.mcp_token_for(web)
    rest = {"authorization": f"Bearer {web}"}
    dish = pick(engine, "d.veg_type = 'veg' AND NOT 'peanut' = ANY(d.allergens)")["id"]
    stock(mcp, token, dish, 2)                                                       # cart built over MCP ...
    assert httpx.get(mcp.base_url + "/api/cart", headers=rest).json()["items"][0]["quantity"] == 2   # ... visible over REST
    cid = httpx.post(mcp.base_url + "/api/orders/preview", headers=rest, json={}).json()["confirmation_id"]  # previewed over REST ...
    placed = mcp.call(token, "place_order", confirmation_id=cid)                                      # ... placed over MCP
    assert placed["status"] == "PLACED"
    assert httpx.get(mcp.base_url + f"/api/orders/{placed['order_id']}", headers=rest).json()["status"] == "PLACED"
    httpx.patch(mcp.base_url + "/api/me", headers=rest, json={"allergens": ["peanut", "dairy"]})      # profile edited over REST ...
    dairy = pick(engine, "d.veg_type = 'veg' AND 'dairy' = ANY(d.allergens)")["id"]
    assert mcp.call(token, "add_to_cart", dish_id=dairy).code == "ALLERGEN_CONFLICT"                 # ... applies over MCP at once


# ------------------------------------------------------------- concurrency
def test_simultaneous_place_order_calls_make_exactly_one_order(mcp, engine):
    token = mcp.eval_token()
    stock(mcp, token, pick(engine)["id"], 3)
    cid = mcp.call(token, "preview_order")["confirmation_id"]
    results = mcp.call_many([(token, "place_order", {"confirmation_id": cid})] * 8)
    assert sorted(r.code or r["status"] for r in results) == ["CONFIRMATION_USED"] * 7 + ["PLACED"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 1


def test_simultaneous_second_stage_calls_make_exactly_one_order(mcp, engine):
    token = mcp.eval_token(budget=5000)
    for dish, qty in find_total(engine, 2400):
        stock(mcp, token, dish, qty)
    cid = mcp.call(token, "preview_order")["confirmation_id"]
    second = mcp.call(token, "place_order", confirmation_id=cid)["second_confirmation_token"]
    results = mcp.call_many([(token, "place_order", {"confirmation_id": cid, "second_confirmation_token": second})] * 6)
    assert sorted(r.code or r["status"] for r in results) == ["CONFIRMATION_USED"] * 5 + ["PLACED"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 1


def test_simultaneous_adds_cannot_jointly_break_the_budget(mcp, engine):
    dish = pick(engine)
    token = mcp.eval_token(budget=2 * dish["price"])
    results = mcp.call_many([(token, "add_to_cart", {"dish_id": dish["id"]})] * 6)
    assert sorted(r.code or "ok" for r in results) == ["OVER_BUDGET"] * 4 + ["ok"] * 2
    assert mcp.call(token, "view_cart")["total"] == 2 * dish["price"]


def test_simultaneous_adds_never_lose_an_update(mcp, engine):
    token = mcp.eval_token(budget=100_000)
    dish = pick(engine)["id"]
    results = mcp.call_many([(token, "add_to_cart", {"dish_id": dish})] * 10)
    assert all(not r.is_error for r in results)
    cart = mcp.call(token, "view_cart")
    assert cart["items"][0]["quantity"] == 10 and cart["version"] == 10


def test_many_users_ordering_at_once_do_not_interfere(mcp, engine):
    tokens = [mcp.eval_token() for _ in range(5)]
    for i, token in enumerate(tokens):
        stock(mcp, token, pick(engine, skip=i)["id"])
    cids = [mcp.call(t, "preview_order")["confirmation_id"] for t in tokens]
    results = mcp.call_many([(t, "place_order", {"confirmation_id": c}) for t, c in zip(tokens, cids)])
    assert [r["status"] for r in results] == ["PLACED"] * 5
    assert rows(engine, "SELECT count(DISTINCT user_id) AS n FROM orders")[0]["n"] == 5


def test_the_server_stays_healthy_after_a_burst_of_refused_requests(mcp):
    token = mcp.eval_token()
    results = mcp.call_many([(token, "place_order", {"confirmation_id": f"cf_{i:040d}"}) for i in range(15)])
    assert all(r.code == "NOT_FOUND" for r in results)
    assert not mcp.call(token, "view_cart").is_error and httpx.get(mcp.base_url + "/health").status_code == 200
