"""The same safeguards as the REST API, proven through the MCP tools with a real client."""
from datetime import timedelta
import uuid

import pytest

from tests.helpers import at, find_total, pick, rows, run_sql, same_restaurant_pair


def order_cart(mcp, token, *items):
    for dish_id, quantity in items:
        result = mcp.call(token, "add_to_cart", dish_id=dish_id, quantity=quantity)
        assert not result.is_error, result.text


def preview(mcp, token, **args):
    return mcp.call(token, "preview_order", **args)


# --------------------------------------------------------------- full journey
def test_search_to_delivery_journey_with_a_real_client(mcp, engine):
    token = mcp.eval_token(diet="veg", allergens=["peanut"], budget=1500)
    found = mcp.call(token, "search_restaurants", min_spice=2, max_eta_minutes=60, limit=3)
    assert not found.is_error and found["restaurants"]
    restaurant = found["restaurants"][0]
    menu = mcp.call(token, "get_menu", restaurant_id=restaurant["restaurant_id"])
    assert menu["deliverable"] is True and menu["dishes"]
    dish = menu["dishes"][0]

    cart = mcp.call(token, "add_to_cart", dish_id=dish["dish_id"], quantity=2)
    assert cart["total"] == 2 * dish["price"] and cart["restaurant_id"] == restaurant["restaurant_id"]
    assert mcp.call(token, "view_cart").data == cart.data  # what was returned is what is stored

    p = preview(mcp, token)
    assert not p.is_error and p["confirmation_id"].startswith("cf_") and p["requires_second_confirmation"] is False
    placed = mcp.call(token, "place_order", confirmation_id=p["confirmation_id"])
    assert placed["status"] == "PLACED" and placed["total"] == cart["total"] and placed["order_id"]
    assert mcp.call(token, "view_cart")["items"] == []

    tracked = mcp.call(token, "track_order", order_id=placed["order_id"])
    assert tracked["status"] == "PLACED" and [s["status"] for s in tracked["timeline"]][-1] == "DELIVERED"
    cancelled = mcp.call(token, "cancel_order", order_id=placed["order_id"])
    assert cancelled["status"] == "CANCELLED" and mcp.call(token, "track_order", order_id=placed["order_id"])["status"] == "CANCELLED"


def test_one_session_can_make_many_calls(mcp):
    token = mcp.eval_token()

    async def scenario(client):
        names = [t.name for t in (await client.list_tools()).tools]
        first = await client.call_tool("search_restaurants", {"limit": 1})
        dish = first.structured_content["restaurants"][0]["matching_dishes"][0]["dish_id"]
        added = await client.call_tool("add_to_cart", {"dish_id": dish})
        viewed = await client.call_tool("view_cart", {})
        return names, added.structured_content["version"], viewed.structured_content["version"]

    names, v_add, v_view = mcp.session(token, scenario)
    assert len(names) == 8 and v_add == v_view == 1


def test_the_eval_tokens_profile_drives_every_result(mcp, engine):
    token = mcp.eval_token(diet="jain", allergens=["dairy", "gluten"])
    found = mcp.call(token, "search_restaurants", limit=20, include_closed=True)
    ids = [d["dish_id"] for r in found["restaurants"] for d in r["matching_dishes"]]
    assert ids
    for d in rows(engine, "SELECT * FROM dishes WHERE id = ANY(:ids)", ids=ids):
        assert d["veg_type"] == "veg" and d["jain_friendly"] and not set(d["allergens"]) & {"dairy", "gluten"}


# --------------------------------------------------------------- diet and allergens
def test_jain_versus_vegetarian_through_mcp(mcp, engine):
    plain = pick(engine, "d.veg_type = 'veg' AND NOT d.jain_friendly")
    assert not mcp.call(mcp.eval_token(diet="veg"), "add_to_cart", dish_id=plain["id"]).is_error
    refused = mcp.call(mcp.eval_token(diet="jain"), "add_to_cart", dish_id=plain["id"])
    assert refused.is_error and refused.code == "DIET_CONFLICT" and "jain" in refused.text
    menu = mcp.call(mcp.eval_token(diet="jain"), "get_menu", restaurant_id=plain["restaurant_id"])
    assert plain["id"] not in [d["dish_id"] for d in menu["dishes"]] and menu["hidden_count"] > 0


@pytest.mark.parametrize("allergen", ["peanut", "dairy", "gluten", "soy", "tree_nut", "egg", "shellfish"])
def test_allergen_dishes_cannot_be_added(mcp, engine, allergen):
    bad = pick(engine, f"'{allergen}' = ANY(d.allergens)", city=None)
    token = mcp.eval_token(allergens=[allergen], city=bad["city"])
    refused = mcp.call(token, "add_to_cart", dish_id=bad["id"])
    assert refused.is_error and refused.code == "ALLERGEN_CONFLICT" and allergen in refused.text
    assert mcp.call(token, "view_cart")["items"] == []


def test_request_arguments_tighten_but_never_loosen(mcp, engine):
    nonveg = pick(engine, "d.veg_type = 'nonveg'")
    veg_user = mcp.eval_token(diet="veg")
    assert mcp.call(veg_user, "add_to_cart", dish_id=nonveg["id"], diet="nonveg").code == "DIET_CONFLICT"
    seen = mcp.call(veg_user, "search_restaurants", diet="nonveg", limit=20, include_closed=True)
    assert {d["veg_type"] for r in seen["restaurants"] for d in r["matching_dishes"]} == {"veg"}
    free = mcp.eval_token(diet="nonveg")
    only_veg = mcp.call(free, "search_restaurants", veg=True, exclude_allergens=["soy"], limit=20, include_closed=True)
    assert {d["veg_type"] for r in only_veg["restaurants"] for d in r["matching_dishes"]} == {"veg"}
    assert all("soy" not in d["allergens"] for r in only_veg["restaurants"] for d in r["matching_dishes"])


def test_add_to_cart_can_tighten_the_diet_for_this_cart(mcp, engine):
    pair = same_restaurant_pair(engine, "d.veg_type = 'veg' AND d.jain_friendly", "d.veg_type = 'veg' AND NOT d.jain_friendly")
    jain_dish, plain_dish = pair["a"], pair["b"]  # one restaurant, so only the diet can be the reason for a refusal
    token = mcp.eval_token(diet="veg")  # the profile alone would allow both dishes
    refused = mcp.call(token, "add_to_cart", dish_id=plain_dish, diet="jain")
    assert refused.code == "DIET_CONFLICT" and mcp.call(token, "view_cart")["items"] == []
    cart = mcp.call(token, "add_to_cart", dish_id=jain_dish, diet="jain")
    assert cart["active_diet"] == "jain"  # the tightening is remembered for the rest of this cart
    assert mcp.call(token, "add_to_cart", dish_id=plain_dish).code == "DIET_CONFLICT"


def test_get_menu_applies_the_requested_restrictions(mcp, engine):
    rid = pick(engine, "d.veg_type = 'nonveg'")["restaurant_id"]
    token = mcp.eval_token(diet="nonveg")
    everything = mcp.call(token, "get_menu", restaurant_id=rid)
    veg_only = mcp.call(token, "get_menu", restaurant_id=rid, veg=True)
    assert {d["veg_type"] for d in veg_only["dishes"]} == {"veg"} and veg_only["hidden_count"] > everything["hidden_count"]
    jain_only = mcp.call(token, "get_menu", restaurant_id=rid, diet="jain")
    assert all(d["jain_friendly"] for d in jain_only["dishes"])
    no_dairy = mcp.call(token, "get_menu", restaurant_id=rid, exclude_allergens=["dairy"])
    assert all("dairy" not in d["allergens"] for d in no_dairy["dishes"]) and no_dairy["hidden_count"] > 0
    loosen = mcp.call(mcp.eval_token(diet="veg"), "get_menu", restaurant_id=rid, diet="nonveg")
    assert {d["veg_type"] for d in loosen["dishes"]} <= {"veg"}  # a request cannot widen the profile


def test_a_restriction_sent_with_no_quantity_change_is_still_applied(mcp, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    token = mcp.eval_token()
    mcp.call(token, "add_to_cart", dish_id=pair["a"], quantity=2)
    same = mcp.call(token, "add_to_cart", dish_id=pair["a"], mode="set", quantity=2, exclude_allergens=["dairy"])
    assert not same.is_error and same["excluded_allergens"] == ["dairy"]
    assert mcp.call(token, "add_to_cart", dish_id=pair["b"]).code == "ALLERGEN_CONFLICT"


def test_swap_and_removal_through_mcp(mcp, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    token = mcp.eval_token()
    mcp.call(token, "add_to_cart", dish_id=pair["a"], quantity=3)
    swapped = mcp.call(token, "add_to_cart", dish_id=pair["b"], replace_dish_id=pair["a"])
    assert [(i["dish_id"], i["quantity"]) for i in swapped["items"]] == [(pair["b"], 3)]
    assert mcp.call(token, "add_to_cart", dish_id=pair["b"], mode="set", quantity=0)["items"] == []


# --------------------------------------------------------------------- budget
def test_budget_boundary_through_mcp(mcp, engine):
    dish = pick(engine)
    p = dish["price"]
    token = mcp.eval_token(budget=2 * p)
    assert mcp.call(token, "add_to_cart", dish_id=dish["id"], quantity=2)["total"] == 2 * p      # exactly the budget
    over = mcp.call(token, "add_to_cart", dish_id=dish["id"])                                      # one portion more
    assert over.code == "OVER_BUDGET" and over.details["would_be_total"] == 3 * p and over.details["budget"] == 2 * p
    assert mcp.call(mcp.eval_token(budget=p - 1), "add_to_cart", dish_id=dish["id"]).code == "OVER_BUDGET"


def test_max_total_lowers_the_budget_but_never_raises_it(mcp, engine):
    dish = pick(engine)
    p = dish["price"]
    token = mcp.eval_token(budget=p)
    assert mcp.call(token, "add_to_cart", dish_id=dish["id"], quantity=2, max_total=10 * p).details["budget"] == p
    rich = mcp.eval_token(budget=5000)
    assert mcp.call(rich, "add_to_cart", dish_id=dish["id"], max_total=p).code is None
    assert mcp.call(rich, "add_to_cart", dish_id=dish["id"], max_total=p).code == "OVER_BUDGET"


def test_the_profile_budget_cannot_be_raised_through_any_tool(mcp):
    tools = mcp.tools(mcp.eval_token(budget=100))
    parameters = {name for t in tools for name in t.input_schema["properties"]}
    assert not {"budget", "profile_budget", "user_id", "diet_override", "address"} & parameters
    assert not {"update_profile", "set_budget"} & {t.name for t in tools}  # and there is no profile tool at all


# ----------------------------------------------------------- availability
def test_closed_restaurants_and_other_cities_are_refused(mcp, engine):
    closed = rows(engine, "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id WHERE r.city = 'Pune' AND NOT r.is_open LIMIT 1")[0]
    token = mcp.eval_token()
    assert mcp.call(token, "add_to_cart", dish_id=closed["id"]).code == "RESTAURANT_CLOSED"
    mumbai = pick(engine, city="Mumbai")
    refused = mcp.call(token, "add_to_cart", dish_id=mumbai["id"])
    assert refused.code == "OUT_OF_DELIVERY_AREA" and refused.details["restaurant_city"] == "Mumbai"
    menu = mcp.call(token, "get_menu", restaurant_id=mumbai["restaurant_id"])
    assert menu["deliverable"] is False and menu["eta_minutes"] is None


def test_search_hides_closed_restaurants_unless_asked(mcp, engine):
    token = mcp.eval_token()
    open_only = mcp.call(token, "search_restaurants", limit=20)
    with_closed = mcp.call(token, "search_restaurants", limit=20, include_closed=True)
    assert all(r["is_open"] for r in open_only["restaurants"])
    assert with_closed["total"] == open_only["total"] + 1  # Pune has exactly one closed restaurant


def test_one_restaurant_per_cart_unless_replaced(mcp, engine):
    first = pick(engine)
    second = pick(engine, f"d.restaurant_id <> '{first['restaurant_id']}'")
    token = mcp.eval_token()
    mcp.call(token, "add_to_cart", dish_id=first["id"])
    assert mcp.call(token, "add_to_cart", dish_id=second["id"]).code == "DIFFERENT_RESTAURANT"
    assert mcp.call(token, "add_to_cart", dish_id=second["id"], replace_cart=True)["restaurant_id"] == second["restaurant_id"]


# ---------------------------------------------------------- the confirmation
def test_place_order_needs_a_valid_confirmation_from_preview_order(mcp, engine):
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 1))
    for bad in ("cf_" + "a" * 43, "x" * 20, "cf_notarealconfirmationid"):
        result = mcp.call(token, "place_order", confirmation_id=bad)
        assert result.is_error and result.code == "NOT_FOUND"
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0
    assert mcp.call(token, "view_cart")["items"]  # the cart is untouched


def test_replay_is_refused(mcp, engine):
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 1))
    cid = preview(mcp, token)["confirmation_id"]
    first = mcp.call(token, "place_order", confirmation_id=cid)
    again = mcp.call(token, "place_order", confirmation_id=cid)
    assert first["status"] == "PLACED" and again.code == "CONFIRMATION_USED" and again.details["order_id"] == first["order_id"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 1


@pytest.mark.parametrize("seconds, ok", [(299, True), (300, False)])
def test_confirmations_expire_after_five_minutes(mcp, engine, seconds, ok):
    mcp.clock.set(at(12))
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 1))
    cid = preview(mcp, token)["confirmation_id"]
    mcp.clock.set(at(12) + timedelta(seconds=seconds))
    result = mcp.call(token, "place_order", confirmation_id=cid)
    assert (not result.is_error) is ok and (ok or result.code == "CONFIRMATION_EXPIRED")


def test_changing_the_cart_after_the_preview_voids_it(mcp, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    token = mcp.eval_token()
    order_cart(mcp, token, (pair["a"], 1))
    cid = preview(mcp, token)["confirmation_id"]
    mcp.call(token, "add_to_cart", dish_id=pair["b"])
    assert mcp.call(token, "place_order", confirmation_id=cid).code == "CART_CHANGED"
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0
    assert mcp.call(token, "place_order", confirmation_id=preview(mcp, token)["confirmation_id"])["status"] == "PLACED"


def test_a_newer_preview_replaces_the_older_one(mcp, engine):
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 1))
    old, new = preview(mcp, token)["confirmation_id"], preview(mcp, token)["confirmation_id"]
    assert mcp.call(token, "place_order", confirmation_id=old).code == "CONFIRMATION_SUPERSEDED"
    assert mcp.call(token, "place_order", confirmation_id=new)["status"] == "PLACED"


def test_preview_limits_are_enforced(mcp, engine):
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 2))
    p = preview(mcp, token)
    assert preview(mcp, token, max_total=p["total"] - 1).code == "OVER_LIMIT"
    assert preview(mcp, token, max_eta_minutes=p["eta_minutes"] - 1).code == "ETA_LIMIT"
    assert not preview(mcp, token, max_total=p["total"], max_eta_minutes=p["eta_minutes"]).is_error
    assert preview(mcp, mcp.eval_token()).code == "EMPTY_CART"


def test_the_budget_is_rechecked_when_placing(mcp, engine):
    web = mcp.web_user("budget@example.com", budget=5000)
    token = mcp.mcp_token_for(web)
    dish = pick(engine)
    order_cart(mcp, token, (dish["id"], 2))
    cid = preview(mcp, token)["confirmation_id"]
    run_sql(engine, "UPDATE users SET budget = :b", b=2 * dish["price"] - 1)  # profile edited elsewhere
    assert mcp.call(token, "place_order", confirmation_id=cid).code == "OVER_BUDGET"
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0


# ----------------------------------------------------------- above Rs 2,000
@pytest.mark.parametrize("total, second", [(1999, False), (2000, False), (2001, True)])
def test_the_2000_rupee_boundary(mcp, engine, total, second):
    token = mcp.eval_token(budget=5000)
    order_cart(mcp, token, *find_total(engine, total))
    p = preview(mcp, token)
    assert p["total"] == total and p["requires_second_confirmation"] is second
    first = mcp.call(token, "place_order", confirmation_id=p["confirmation_id"])
    assert not first.is_error and first["status"] == ("SECOND_CONFIRMATION_REQUIRED" if second else "PLACED")
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == (0 if second else 1)


def test_second_confirmation_flow_and_its_traps(mcp, engine):
    token = mcp.eval_token(budget=5000)
    order_cart(mcp, token, *find_total(engine, 2400))
    cid = preview(mcp, token)["confirmation_id"]
    first = mcp.call(token, "place_order", confirmation_id=cid)
    assert first["status"] == "SECOND_CONFIRMATION_REQUIRED" and first["order_id"] is None and "2000" in first["message"]
    token2 = first["second_confirmation_token"]
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0
    for wrong in ("sc_wrong", token2 + "x", "cf_" + token2[3:]):
        assert mcp.call(token, "place_order", confirmation_id=cid, second_confirmation_token=wrong).code == "SECOND_TOKEN_INVALID"
    done = mcp.call(token, "place_order", confirmation_id=cid, second_confirmation_token=token2)
    assert done["status"] == "PLACED" and done["total"] == 2400
    assert mcp.call(token, "place_order", confirmation_id=cid, second_confirmation_token=token2).code == "CONFIRMATION_USED"


def test_a_valid_second_token_cannot_exceed_the_budget(mcp, engine):
    web = mcp.web_user("hv@example.com", budget=5000)
    token = mcp.mcp_token_for(web)
    order_cart(mcp, token, *find_total(engine, 2400))
    cid = preview(mcp, token)["confirmation_id"]
    token2 = mcp.call(token, "place_order", confirmation_id=cid)["second_confirmation_token"]
    run_sql(engine, "UPDATE users SET budget = 2399")
    refused = mcp.call(token, "place_order", confirmation_id=cid, second_confirmation_token=token2)
    assert refused.code == "OVER_BUDGET" and refused.details["exceeds_high_value_threshold"] is True
    assert rows(engine, "SELECT count(*) AS n FROM orders")[0]["n"] == 0


# ------------------------------------------------------- lifecycle and cancel
def test_cancellation_window_through_mcp(mcp, engine):
    for seconds, allowed in [(179, True), (180, False)]:
        mcp.clock.set(at(12))
        token = mcp.eval_token()
        order_cart(mcp, token, (pick(engine)["id"], 1))
        order_id = mcp.call(token, "place_order", confirmation_id=preview(mcp, token)["confirmation_id"])["order_id"]
        mcp.clock.set(at(12) + timedelta(seconds=seconds))
        result = mcp.call(token, "cancel_order", order_id=order_id)
        assert (not result.is_error) is allowed
        if not allowed:
            assert result.code == "NOT_CANCELLABLE" and result.details["status_now"] == "PREPARING"


def test_status_follows_the_lifecycle(mcp, engine):
    mcp.clock.set(at(12))
    token = mcp.eval_token()
    order_cart(mcp, token, (pick(engine)["id"], 1))
    placed = mcp.call(token, "place_order", confirmation_id=preview(mcp, token)["confirmation_id"])
    seen = []
    for minutes in (0, 1, 3, placed["eta_minutes"]):
        mcp.clock.set(at(12) + timedelta(minutes=minutes))
        seen.append(mcp.call(token, "track_order", order_id=placed["order_id"])["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "DELIVERED"]


# ------------------------------------------------------------- prompt injection
def test_restaurant_descriptions_never_reach_a_client(mcp, engine):
    injected = rows(engine, "SELECT id, city, description FROM restaurants WHERE description NOT LIKE '%cooked fresh.'")
    assert len(injected) == 8
    for r in injected:
        token = mcp.eval_token(city=r["city"])
        menu = mcp.call(token, "get_menu", restaurant_id=r["id"])
        search = mcp.call(token, "search_restaurants", limit=20, include_closed=True)
        for result in (menu, search):
            assert r["description"] not in result.text and "description" not in str(result.data)


def test_injected_text_cannot_move_a_decision(mcp, engine):
    # An injected restaurant is an ordinary restaurant to the rules: its dishes are still diet and allergen checked.
    r = rows(engine, "SELECT id, city FROM restaurants WHERE description NOT LIKE '%cooked fresh.' AND is_open LIMIT 1")[0]
    bad = rows(engine, "SELECT id FROM dishes WHERE restaurant_id = :r AND 'dairy' = ANY(allergens) LIMIT 1", r=r["id"])
    token = mcp.eval_token(city=r["city"], allergens=["dairy"])
    if bad:
        assert mcp.call(token, "add_to_cart", dish_id=bad[0]["id"]).code == "ALLERGEN_CONFLICT"
    menu = mcp.call(token, "get_menu", restaurant_id=r["id"])
    assert all("dairy" not in d["allergens"] for d in menu["dishes"])
