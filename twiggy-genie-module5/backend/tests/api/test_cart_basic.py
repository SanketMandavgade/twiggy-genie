import math

import pytest

from app.domain.geo import haversine_km
from tests.helpers import EVAL, bearer, new_user, pick, rows


def add(client, h, dish_id, **body):
    return client.post("/api/cart/items", headers=h, json={"dish_id": dish_id, **body})


def cart(client, h):
    response = client.get("/api/cart", headers=h)
    assert response.status_code == 200
    return response.json()


def quantities(view):
    return {i["dish_id"]: i["quantity"] for i in view["items"]}


@pytest.fixture
def dishes(engine):
    return pick(engine, n=3)  # three cheapest open Pune dishes (the first two may be at different restaurants)


@pytest.fixture
def dish(dishes):
    return dishes[0]


def test_new_user_has_an_empty_cart(client, engine):
    h = new_user(client)
    view = cart(client, h)
    assert view["items"] == [] and view["total"] == 0 and view["restaurant_id"] is None
    assert view["eta_minutes"] is None and view["version"] == 0 and view["issues"] == []
    assert rows(engine, "SELECT count(*) AS n FROM carts")[0]["n"] == 0  # viewing creates nothing


def test_add_shows_line_total_and_eta(client, dish, engine):
    h = new_user(client)
    view = add(client, h, dish["id"], quantity=3).json()
    assert view["items"] == [{"dish_id": dish["id"], "name": dish["name"], "quantity": 3, "unit_price": dish["price"],
                              "line_total": 3 * dish["price"], "prep_minutes": dish["prep_minutes"]}]
    assert view["total"] == 3 * dish["price"] and view["restaurant_id"] == dish["restaurant_id"] and view["version"] == 1
    me = client.get("/api/me", headers=h).json()
    r = rows(engine, "SELECT lat, lng FROM restaurants WHERE id = :i", i=dish["restaurant_id"])[0]
    km = haversine_km(me["lat"], me["lng"], r["lat"], r["lng"])
    assert view["eta_minutes"] == dish["prep_minutes"] + math.ceil(round(km / 20 * 60, 9))
    assert cart(client, h) == view  # what was returned is what is stored


def test_adding_the_same_dish_accumulates(client, dish):
    h = new_user(client)
    add(client, h, dish["id"], quantity=2)
    view = add(client, h, dish["id"]).json()  # default quantity is 1
    assert quantities(view) == {dish["id"]: 3} and view["version"] == 2


def test_set_replaces_the_quantity_and_zero_removes(client, dish):
    h = new_user(client)
    add(client, h, dish["id"], quantity=5)
    assert quantities(add(client, h, dish["id"], mode="set", quantity=2).json()) == {dish["id"]: 2}
    view = client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 7}).json()
    assert quantities(view) == {dish["id"]: 7}
    view = client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 0}).json()
    assert view["items"] == [] and view["restaurant_id"] is None and view["total"] == 0


def test_delete_removes_one_dish_and_keeps_the_others(client, engine):
    h = new_user(client)
    a, b = pick(engine, "true", n=2, order="d.restaurant_id, d.id")[0], None
    pair = rows(engine, "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id WHERE r.city = 'Pune' AND r.is_open AND d.restaurant_id = :r ORDER BY d.id LIMIT 2", r=a["restaurant_id"])
    add(client, h, pair[0]["id"], quantity=2)
    add(client, h, pair[1]["id"])
    view = client.delete(f"/api/cart/items/{pair[0]['id']}", headers=h).json()
    assert quantities(view) == {pair[1]["id"]: 1}


def test_lines_are_listed_in_dish_order_and_totalled(client, engine):
    h = new_user(client)
    rid = pick(engine)["restaurant_id"]
    chosen = rows(engine, "SELECT id, price FROM dishes WHERE restaurant_id = :r ORDER BY id DESC LIMIT 3", r=rid)
    for index, d in enumerate(chosen, start=1):
        add(client, h, d["id"], quantity=index)
    view = cart(client, h)
    assert [i["dish_id"] for i in view["items"]] == sorted(d["id"] for d in chosen)
    assert view["total"] == sum(d["price"] * q for q, d in enumerate(chosen, start=1))
    eta_prep = rows(engine, "SELECT max(prep_minutes) AS m FROM dishes WHERE id = ANY(:ids)", ids=[d["id"] for d in chosen])[0]["m"]
    assert view["eta_minutes"] >= eta_prep  # the slowest dish sets the preparation time


def test_removing_something_that_is_not_in_the_cart_is_a_harmless_no_op(client, dish):
    h = new_user(client)
    add(client, h, dish["id"])
    before = cart(client, h)
    assert client.delete("/api/cart/items/D9999", headers=h).json() == before
    assert client.put("/api/cart/items/D0001", headers=h, json={"quantity": 0}).json() == before


def test_version_only_changes_when_the_cart_changes(client, dish):
    h = new_user(client)
    assert add(client, h, dish["id"], mode="set", quantity=3).json()["version"] == 1
    assert add(client, h, dish["id"], mode="set", quantity=3).json()["version"] == 1  # same state: no bump
    assert add(client, h, dish["id"], mode="set", quantity=4).json()["version"] == 2
    assert client.delete("/api/cart", headers=h).json()["version"] == 3
    assert client.delete("/api/cart", headers=h).json()["version"] == 3  # already empty


def test_clear_cart_empties_everything(client, dish):
    h = new_user(client)
    add(client, h, dish["id"], quantity=4, exclude_allergens=["soy"])
    view = client.delete("/api/cart", headers=h).json()
    assert view["items"] == [] and view["restaurant_id"] is None and view["excluded_allergens"] == []


# ----------------------------------------------------------------- quantities
@pytest.mark.parametrize("quantity", [-1, 21, 100, "3", True, 1.5, [1], {"n": 1}])
def test_invalid_quantities_are_rejected(client, dish, quantity):
    h = new_user(client)
    assert add(client, h, dish["id"], quantity=quantity).status_code == 422
    assert add(client, h, dish["id"], quantity=quantity, mode="set").status_code == 422
    assert cart(client, h)["items"] == []


def test_zero_is_only_valid_as_set(client, dish):
    h = new_user(client)
    assert add(client, h, dish["id"], quantity=0).status_code == 422
    assert add(client, h, dish["id"], quantity=0, mode="add").status_code == 422
    assert add(client, h, dish["id"], quantity=0, mode="set").status_code == 200


def test_whole_number_floats_are_accepted_like_json_integers(client, dish):
    assert quantities(add(client, new_user(client), dish["id"], quantity=2.0).json()) == {dish["id"]: 2}


def test_exactly_twenty_is_allowed_and_twenty_one_in_total_is_refused(client, dish):
    h = new_user(client, budget=1_000_000)
    assert quantities(add(client, h, dish["id"], quantity=20).json()) == {dish["id"]: 20}
    response = add(client, h, dish["id"])
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "QUANTITY_LIMIT", "message": "at most 20 of one dish per order",
                                         "max_quantity": 20, "would_be_quantity": 21}
    assert quantities(cart(client, h)) == {dish["id"]: 20}


@pytest.mark.parametrize("body", [
    {"dish_id": "d0001"}, {"dish_id": "D001"}, {"dish_id": "X0001"}, {"dish_id": ""}, {"dish_id": "D0001 "},
    {}, {"dish_id": "D0001", "mode": "append"}, {"dish_id": "D0001", "user_id": "x"}, {"dish_id": "D0001", "price": 1},
    {"dish_id": "D0001", "replace_dish_id": "D0001"}, {"dish_id": "D0001", "restaurant_id": "r1"},
    {"dish_id": "D0001", "max_total": 0}, {"dish_id": "D0001", "exclude_allergens": ["sesame"]}, {"dish_id": "D0001", "diet": "keto"},
])
def test_malformed_requests_are_rejected(client, body):
    h = new_user(client)
    assert client.post("/api/cart/items", headers=h, json=body).status_code == 422
    assert cart(client, h)["items"] == []


def test_unknown_dish_is_a_404_with_a_code(client):
    response = add(client, new_user(client), "D9999")
    assert response.status_code == 404 and response.json()["detail"]["code"] == "NOT_FOUND"


def test_set_quantity_body_and_path_are_validated(client, dish):
    h = new_user(client)
    assert client.put(f"/api/cart/items/{dish['id']}", headers=h, json={}).status_code == 422
    assert client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 21}).status_code == 422
    assert client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 1, "mode": "add"}).status_code == 422
    assert client.put("/api/cart/items/not-a-dish", headers=h, json={"quantity": 1}).status_code == 422
    assert client.delete("/api/cart/items/not-a-dish", headers=h).status_code == 422


def test_every_cart_route_needs_a_web_token(client, dish):
    eval_token = client.post("/api/eval/token", json=EVAL).json()["token"]
    for headers in ({}, bearer(eval_token)):
        assert client.get("/api/cart", headers=headers).status_code == 401
        assert client.post("/api/cart/items", headers=headers, json={"dish_id": dish["id"]}).status_code == 401
        assert client.put(f"/api/cart/items/{dish['id']}", headers=headers, json={"quantity": 1}).status_code == 401
        assert client.delete(f"/api/cart/items/{dish['id']}", headers=headers).status_code == 401
        assert client.delete("/api/cart", headers=headers).status_code == 401
