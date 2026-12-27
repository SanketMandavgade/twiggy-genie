from datetime import datetime

import pytest

from app.domain.clock import IST
from tests.helpers import new_user, pick, rows, run_sql, same_restaurant_pair


def add(client, h, dish_id, **body):
    return client.post("/api/cart/items", headers=h, json={"dish_id": dish_id, **body})


def cart(client, h):
    return client.get("/api/cart", headers=h).json()


def at(hour, minute=0):
    return datetime(2026, 12, 24, hour, minute, tzinfo=IST)


# --------------------------------------------------------------------- budget
def test_a_total_exactly_equal_to_the_budget_is_allowed(client, engine):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=2 * p)
    view = add(client, h, dish["id"], quantity=2).json()
    assert view["total"] == 2 * p == view["budget"] and view["issues"] == []


def test_one_rupee_over_the_budget_is_refused_with_the_numbers(client, engine):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=2 * p)
    add(client, h, dish["id"], quantity=2)
    before = cart(client, h)
    response = add(client, h, dish["id"])  # total would be 3p
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "OVER_BUDGET", "message": f"total {3 * p} would be above the budget {2 * p}",
        "would_be_total": 3 * p, "budget": 2 * p, "profile_budget": 2 * p, "exceeds_high_value_threshold": False}
    assert cart(client, h) == before


def test_a_budget_one_rupee_too_small_refuses_the_second_portion(client, engine):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=2 * p - 1)
    assert add(client, h, dish["id"]).status_code == 200
    assert add(client, h, dish["id"]).status_code == 409
    assert add(client, new_user(client, budget=p - 1), dish["id"]).status_code == 409  # not even one


def test_the_budget_covers_the_whole_cart_not_each_line(client, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    exact = pair["a_price"] + pair["b_price"]
    h = new_user(client, budget=exact)
    assert add(client, h, pair["a"]).status_code == 200 and add(client, h, pair["b"]).status_code == 200
    h2 = new_user(client, budget=exact - 1)
    add(client, h2, pair["a"])
    assert add(client, h2, pair["b"]).json()["detail"]["code"] == "OVER_BUDGET"


def test_a_request_limit_can_lower_the_budget_but_never_raise_it(client, engine):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=5000)
    assert add(client, h, dish["id"], max_total=p).status_code == 200          # exactly the limit
    refused = add(client, h, dish["id"], max_total=p)                          # a second one would exceed it
    assert refused.status_code == 409 and refused.json()["detail"]["budget"] == p
    poor = new_user(client, budget=p)
    over = add(client, poor, dish["id"], quantity=2, max_total=10 * p)         # asking for a higher cap changes nothing
    assert over.status_code == 409 and over.json()["detail"]["budget"] == p


def test_high_value_flag_in_the_refusal(client, engine):
    pricey = pick(engine, "d.price >= 120")
    big = add(client, new_user(client, budget=100), pricey["id"], quantity=20).json()["detail"]
    assert big["would_be_total"] == 20 * pricey["price"] > 2000 and big["exceeds_high_value_threshold"] is True
    cheap = pick(engine)
    small = add(client, new_user(client, budget=cheap["price"] - 1), cheap["id"]).json()["detail"]
    assert small["would_be_total"] == cheap["price"] <= 2000 and small["exceeds_high_value_threshold"] is False


def test_making_the_cart_cheaper_is_always_allowed_even_over_budget(client, engine):
    dish = pick(engine)
    p = dish["price"]
    h = new_user(client, budget=5000)
    add(client, h, dish["id"], quantity=4)
    client.patch("/api/me", headers=h, json={"budget": p})                     # budget drops below the cart total
    assert "OVER_BUDGET" in [i["code"] for i in cart(client, h)["issues"]]
    assert add(client, h, dish["id"], mode="set", quantity=5).status_code == 409   # more: refused
    still_over = add(client, h, dish["id"], mode="set", quantity=2)               # fewer: allowed ...
    assert still_over.status_code == 200 and "OVER_BUDGET" in [i["code"] for i in still_over.json()["issues"]]  # ... and flagged
    assert add(client, h, dish["id"], mode="set", quantity=1).json()["issues"] == []


def test_swapping_to_a_cheaper_dish_is_allowed_but_to_a_dearer_one_is_not(client, engine):
    found = rows(engine, "SELECT a.id a, b.id b, a.price ap, b.price bp, a.restaurant_id FROM dishes a JOIN dishes b "
                         "ON a.restaurant_id = b.restaurant_id JOIN restaurants r ON r.id = a.restaurant_id "
                         "WHERE r.city = 'Pune' AND r.is_open AND b.price < a.price AND 2 * b.price > a.price "
                         "ORDER BY a.id, b.id LIMIT 1")[0]
    h = new_user(client, budget=5000)
    add(client, h, found["a"], quantity=2)
    client.patch("/api/me", headers=h, json={"budget": found["ap"]})           # now 2*bp and 2*ap both exceed it
    cheaper = add(client, h, found["b"], replace_dish_id=found["a"])
    assert cheaper.status_code == 200 and cheaper.json()["total"] == 2 * found["bp"]
    dearer = add(client, h, found["a"], replace_dish_id=found["b"])
    assert dearer.status_code == 409 and dearer.json()["detail"]["code"] == "OVER_BUDGET"


def test_a_new_cart_is_judged_on_its_own_total_not_against_the_old_cart(client, engine):
    expensive = pick(engine, "d.price >= 200", order="d.price DESC, d.id")
    other = pick(engine, f"d.restaurant_id <> '{expensive['restaurant_id']}' AND d.price >= 120 AND d.price < {expensive['price']}")
    h = new_user(client, budget=5000)
    add(client, h, expensive["id"], quantity=5)
    client.patch("/api/me", headers=h, json={"budget": other["price"] - 1})
    refused = add(client, h, other["id"], replace_cart=True)  # cheaper than the old cart, but over the budget
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "OVER_BUDGET"
    assert cart(client, h)["restaurant_id"] == expensive["restaurant_id"]


# ----------------------------------------------------------- closed restaurants
def closed_dish(engine, city="Pune"):
    return rows(engine, "SELECT d.id, d.restaurant_id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                        "WHERE r.city = :c AND NOT r.is_open ORDER BY d.id LIMIT 1", c=city)[0]


def test_dishes_from_a_closed_restaurant_cannot_be_added(client, engine):
    dish = closed_dish(engine)
    h = new_user(client)
    response = add(client, h, dish["id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "RESTAURANT_CLOSED"
    assert cart(client, h)["items"] == []
    assert client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 1}).status_code == 409


def test_a_restaurant_that_closes_later_blocks_ordering_but_not_removal(client, engine):
    dish = pick(engine)
    h = new_user(client)
    add(client, h, dish["id"], quantity=2)
    run_sql(engine, "UPDATE restaurants SET is_open = false WHERE id = :r", r=dish["restaurant_id"])
    try:
        assert [i["code"] for i in cart(client, h)["issues"]] == ["RESTAURANT_CLOSED"]
        assert add(client, h, dish["id"]).status_code == 409
        assert client.delete(f"/api/cart/items/{dish['id']}", headers=h).json()["items"] == []
    finally:
        run_sql(engine, "UPDATE restaurants SET is_open = true WHERE id = :r", r=dish["restaurant_id"])


def test_replacing_the_cart_with_a_closed_restaurant_fails_and_keeps_the_old_cart(client, engine):
    dish = pick(engine)
    h = new_user(client)
    add(client, h, dish["id"])
    before = cart(client, h)
    assert add(client, h, closed_dish(engine)["id"], replace_cart=True).status_code == 409
    assert cart(client, h) == before


def test_opening_hours_are_ignored_unless_enforced(client_factory, engine):
    dish = pick(engine, "r.open_hours = '10:00-23:00'")
    client = client_factory(clock=lambda: at(3))  # 03:00: nobody is inside their hours
    assert add(client, new_user(client), dish["id"]).status_code == 200


def test_enforced_opening_hours_decide_who_is_open(client_factory, engine):
    day = pick(engine, "r.open_hours = '10:00-23:00'")
    night = pick(engine, "r.open_hours = '18:00-02:00'", city=None)
    now = [at(12)]
    client = client_factory(clock=lambda: now[0], enforce_open_hours=True)
    day_user, night_user = new_user(client, city=day["city"]), new_user(client, city=night["city"])

    now[0] = at(12)  # noon: the 10-23 restaurant is open, the evening one is not
    assert add(client, day_user, day["id"]).status_code == 200
    assert add(client, night_user, night["id"]).json()["detail"]["code"] == "RESTAURANT_CLOSED"
    now[0] = at(1)   # 01:00: only the after-midnight restaurant is open
    assert add(client, night_user, night["id"]).status_code == 200
    assert add(client, new_user(client, city=day["city"]), day["id"]).json()["detail"]["code"] == "RESTAURANT_CLOSED"
    for hour, minute, expected in [(9, 59, 409), (10, 0, 200), (22, 59, 200), (23, 0, 409)]:
        now[0] = at(hour, minute)
        assert add(client, new_user(client, city=day["city"]), day["id"]).status_code == expected, (hour, minute)


def test_hours_also_shape_search_and_the_cart_view(client_factory, engine):
    day = pick(engine, "r.open_hours = '10:00-23:00'")
    now = [at(12)]
    client = client_factory(clock=lambda: now[0], enforce_open_hours=True)
    h = new_user(client, city=day["city"])
    assert day["restaurant_id"] in {r["restaurant_id"] for r in client.get("/api/restaurants", headers=h, params={"limit": 50}).json()["restaurants"]}
    add(client, h, day["id"])
    now[0] = at(23, 30)  # closes while the cart is full
    assert [i["code"] for i in cart(client, h)["issues"]] == ["RESTAURANT_CLOSED"]
    shown = client.get("/api/restaurants", headers=h, params={"limit": 50, "include_closed": True}).json()["restaurants"]
    assert next(r for r in shown if r["restaurant_id"] == day["restaurant_id"])["is_open"] is False
    assert day["restaurant_id"] not in {r["restaurant_id"] for r in client.get("/api/restaurants", headers=h).json()["restaurants"]}


# ------------------------------------------------- delivery area and restaurants
def test_a_dish_from_another_city_cannot_be_ordered(client, engine):
    mumbai = pick(engine, city="Mumbai")
    h = new_user(client, city="Pune")
    response = add(client, h, mumbai["id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "OUT_OF_DELIVERY_AREA"
    assert response.json()["detail"]["restaurant_city"] == "Mumbai" and cart(client, h)["items"] == []


def test_moving_city_flags_an_existing_cart(client, engine):
    dish = pick(engine)
    h = new_user(client)
    add(client, h, dish["id"])
    client.patch("/api/me", headers=h, json={"city": "Delhi"})
    view = cart(client, h)
    assert [i["code"] for i in view["issues"]] == ["OUT_OF_DELIVERY_AREA"] and view["eta_minutes"] is None
    assert add(client, h, dish["id"]).status_code == 409


def test_one_restaurant_per_cart_unless_replaced(client, engine):
    first = pick(engine)
    second = pick(engine, f"d.restaurant_id <> '{first['restaurant_id']}'")
    h = new_user(client)
    add(client, h, first["id"], quantity=2)
    before = cart(client, h)
    refused = add(client, h, second["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "DIFFERENT_RESTAURANT"
    assert refused.json()["detail"]["current_restaurant_id"] == first["restaurant_id"] and cart(client, h) == before
    replaced = add(client, h, second["id"], replace_cart=True).json()
    assert [(i["dish_id"], i["quantity"]) for i in replaced["items"]] == [(second["id"], 1)]
    assert replaced["restaurant_id"] == second["restaurant_id"] and replaced["version"] == before["version"] + 1


def test_replace_cart_is_harmless_within_the_same_restaurant(client, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    h = new_user(client)
    add(client, h, pair["a"])
    view = add(client, h, pair["b"], replace_cart=True).json()
    assert {i["dish_id"] for i in view["items"]} == {pair["a"], pair["b"]}


def test_a_new_cart_forgets_the_old_carts_restrictions(client, engine):
    first = pick(engine, "NOT ('dairy' = ANY(d.allergens))")
    second = pick(engine, f"d.restaurant_id <> '{first['restaurant_id']}' AND 'dairy' = ANY(d.allergens)")
    h = new_user(client)
    add(client, h, first["id"], exclude_allergens=["dairy"])
    view = add(client, h, second["id"], replace_cart=True).json()  # the dairy rule belonged to the old cart
    assert view["excluded_allergens"] == [] and [i["dish_id"] for i in view["items"]] == [second["id"]]


def test_a_stated_restaurant_must_match_the_dish(client, engine):
    dish = pick(engine)
    other = pick(engine, f"d.restaurant_id <> '{dish['restaurant_id']}'")["restaurant_id"]
    h = new_user(client)
    response = add(client, h, dish["id"], restaurant_id=other)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "RESTAURANT_MISMATCH"
    assert add(client, h, dish["id"], restaurant_id=dish["restaurant_id"]).status_code == 200
