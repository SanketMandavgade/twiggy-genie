import math

import pytest

from app.domain.geo import haversine_km
from tests.helpers import EVAL, bearer, new_user, pick, rows

CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"]


def search(client, headers, **params):
    response = client.get("/api/restaurants", headers=headers, params={"limit": 50, **params})
    assert response.status_code == 200, response.text
    return response.json()


def dish_ids(result):
    return [d["dish_id"] for r in result["restaurants"] for d in r["matching_dishes"]]


def stored(engine, ids):
    return {r["id"]: r for r in rows(engine, "SELECT * FROM dishes WHERE id = ANY(:ids)", ids=list(ids))}


# ------------------------------------------------------------------- access
def test_catalog_needs_a_web_token(client):
    assert client.get("/api/restaurants").status_code == 401
    assert client.get("/api/restaurants/R001/menu").status_code == 401
    eval_token = client.post("/api/eval/token", json=EVAL).json()["token"]
    assert client.get("/api/restaurants", headers=bearer(eval_token)).status_code == 401


# --------------------------------------------------- scope and what is exposed
def test_search_only_covers_the_users_own_city(client, engine):
    for city in CITIES:
        result = search(client, new_user(client, city=city))
        assert result["restaurants"] and {r["city"] for r in result["restaurants"]} == {city}


def test_closed_restaurants_are_hidden_by_default_and_flagged_when_asked_for(client, engine):
    h = new_user(client)
    open_ids = {r["restaurant_id"] for r in search(client, h)["restaurants"]}
    all_ids = search(client, h, include_closed=True)
    closed = {r["restaurant_id"] for r in rows(engine, "SELECT id AS restaurant_id FROM restaurants WHERE city='Pune' AND NOT is_open")}
    assert closed and not (open_ids & closed)
    flagged = {r["restaurant_id"] for r in all_ids["restaurants"] if not r["is_open"]}
    assert flagged == closed and all_ids["total"] == len(open_ids) + len(closed) == 20


def test_restaurant_descriptions_never_appear_even_the_injected_ones(client, engine):
    injected = rows(engine, "SELECT id, city, description FROM restaurants WHERE description NOT LIKE '%cooked fresh.'")
    assert len(injected) == 8
    for r in injected:
        h = new_user(client, city=r["city"])
        text = client.get(f"/api/restaurants/{r['id']}/menu", headers=h).text
        text += client.get("/api/restaurants", headers=h, params={"limit": 50, "include_closed": True}).text
        assert r["description"] not in text and "description" not in text


# ----------------------------------------------------------- diet and allergens
@pytest.mark.parametrize("diet, allowed", [
    ("jain", {("veg", True)}),
    ("veg", {("veg", True), ("veg", False)}),
    ("eggetarian", {("veg", True), ("veg", False), ("egg", False)}),
    ("nonveg", {("veg", True), ("veg", False), ("egg", False), ("nonveg", False)}),
])
def test_search_shows_only_dishes_the_diet_allows(client, engine, diet, allowed):
    result = search(client, new_user(client, diet=diet), include_closed=True)
    seen = {(d["veg_type"], d["jain_friendly"]) for r in result["restaurants"] for d in r["matching_dishes"]}
    assert seen and seen <= allowed
    for d in stored(engine, dish_ids(result)).values():  # the response agrees with the database
        assert (d["veg_type"], d["jain_friendly"] if d["veg_type"] == "veg" else False) in allowed


def test_jain_user_never_sees_an_ordinary_vegetarian_dish(client, engine):
    plain = pick(engine, "d.veg_type = 'veg' AND NOT d.jain_friendly")
    jain_menu = client.get(f"/api/restaurants/{plain['restaurant_id']}/menu", headers=new_user(client, diet="jain")).json()
    veg_menu = client.get(f"/api/restaurants/{plain['restaurant_id']}/menu", headers=new_user(client, diet="veg")).json()
    assert plain["id"] not in {d["dish_id"] for d in jain_menu["dishes"]}
    assert plain["id"] in {d["dish_id"] for d in veg_menu["dishes"]}
    assert jain_menu["hidden_count"] > veg_menu["hidden_count"]


def test_every_menu_in_the_city_respects_the_profile_allergens(client, engine):
    allergens = ["peanut", "dairy", "tree_nut"]
    h = new_user(client, allergens=allergens, diet="veg")
    for r in rows(engine, "SELECT id FROM restaurants WHERE city = 'Pune'"):
        menu = client.get(f"/api/restaurants/{r['id']}/menu", headers=h).json()
        for d in menu["dishes"]:
            assert not set(d["allergens"]) & set(allergens) and d["veg_type"] == "veg"


def test_hidden_count_is_exactly_the_number_of_unsafe_dishes(client, engine):
    h = new_user(client, diet="veg", allergens=["soy"])
    rid = pick(engine, "'soy' = ANY(d.allergens)")["restaurant_id"]
    expected_hidden = rows(engine, "SELECT count(*) AS n FROM dishes WHERE restaurant_id = :r AND (veg_type <> 'veg' OR 'soy' = ANY(allergens))", r=rid)[0]["n"]
    menu = client.get(f"/api/restaurants/{rid}/menu", headers=h).json()
    assert menu["hidden_count"] == expected_hidden > 0 and len(menu["dishes"]) + menu["hidden_count"] == 25


def test_request_parameters_can_tighten_but_never_loosen(client, engine):
    veg_user = new_user(client, diet="veg", allergens=["peanut"])
    loosened = search(client, veg_user, diet="nonveg", include_closed=True)           # tries to see non-veg dishes
    assert {d["veg_type"] for r in loosened["restaurants"] for d in r["matching_dishes"]} == {"veg"}
    nonveg_user = new_user(client, diet="nonveg")
    tightened = search(client, nonveg_user, veg="true", exclude_allergens="soy", include_closed=True)
    ids = dish_ids(tightened)
    assert all(d["veg_type"] == "veg" and "soy" not in d["allergens"] for d in stored(engine, ids).values())
    jain_user = new_user(client, diet="jain")
    assert {d["jain_friendly"] for r in search(client, jain_user, diet="veg")["restaurants"] for d in r["matching_dishes"]} == {True}


def test_unknown_diet_or_allergen_parameters_are_rejected_not_ignored(client):
    h = new_user(client)
    assert client.get("/api/restaurants", headers=h, params={"diet": "keto"}).status_code == 422
    assert client.get("/api/restaurants", headers=h, params={"exclude_allergens": "sesame"}).status_code == 422
    assert client.get("/api/restaurants/R001/menu", headers=h, params={"exclude_allergens": "sesame"}).status_code == 422


# ----------------------------------------------------------------------- filters
def test_cuisine_filter_is_case_insensitive(client, engine):
    cuisine = rows(engine, "SELECT cuisine FROM restaurants WHERE city = 'Pune' AND is_open ORDER BY id LIMIT 1")[0]["cuisine"]
    result = search(client, new_user(client), cuisine=cuisine.upper())
    assert result["restaurants"] and {r["cuisine"] for r in result["restaurants"]} == {cuisine}


def test_price_filter_includes_the_boundary(client, engine):
    h = new_user(client)
    price = pick(engine, "d.price > 150", n=1, skip=3)["price"]
    at_limit = search(client, h, max_price=price)
    prices = [d["price"] for r in at_limit["restaurants"] for d in r["matching_dishes"]]
    assert prices and max(prices) <= price and price in {d["price"] for d in stored(engine, dish_ids(search(client, h))).values()}
    assert max(d["price"] for r in search(client, h, max_price=price - 1)["restaurants"] for d in r["matching_dishes"]) < price


def test_rating_spice_and_text_filters(client, engine):
    h = new_user(client)
    rated = search(client, h, min_rating=4.5)
    assert rated["restaurants"] and all(r["rating"] >= 4.5 for r in rated["restaurants"])
    spicy = search(client, h, min_spice=4)
    assert spicy["restaurants"] and all(d["spice_level"] >= 4 for r in spicy["restaurants"] for d in r["matching_dishes"])
    name = pick(engine)["name"].split(" (")[0]
    found = search(client, h, q=name.lower())
    assert found["restaurants"] and all(name.lower() in d["name"].lower() or name.lower() in r["name"].lower()
                                        for r in found["restaurants"] for d in r["matching_dishes"])
    assert search(client, h, q="zzzz-no-such-thing")["restaurants"] == []


def test_search_text_is_matched_literally_not_as_a_pattern(client):
    h = new_user(client)
    for hostile in ["%", "_", "' OR '1'='1", "'; DROP TABLE dishes; --", "\\"]:
        assert search(client, h, q=hostile)["restaurants"] == []
    assert search(client, h)["total"] > 0  # and nothing was damaged


def test_veg_flag_means_vegetarian_dishes_only(client, engine):
    ids = dish_ids(search(client, new_user(client, diet="nonveg"), veg="true"))
    assert ids and {d["veg_type"] for d in stored(engine, ids).values()} == {"veg"}


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"offset": -1}, {"min_rating": 5.1}, {"min_spice": 6},
                                    {"max_price": 0}, {"max_eta": 0}, {"q": "x" * 101}, {"veg": "maybe"}])
def test_bad_query_parameters_are_rejected(client, params):
    assert client.get("/api/restaurants", headers=new_user(client), params=params).status_code == 422


def test_results_have_a_stable_order_and_pages_fit_together(client):
    h = new_user(client)
    full = search(client, h)["restaurants"]
    keys = [(-r["rating"], r["eta_minutes"], r["restaurant_id"]) for r in full]
    assert keys == sorted(keys) and search(client, h)["restaurants"] == full
    first, second = search(client, h, limit=5, offset=0), search(client, h, limit=5, offset=5)
    assert first["total"] == second["total"] == len(full)
    assert first["restaurants"] + second["restaurants"] == full[:10]
    for r in full:
        dishes = [(-d["rating"], d["price"], d["dish_id"]) for d in r["matching_dishes"]]
        assert dishes == sorted(dishes) and len(dishes) <= 5 and r["matching_dish_count"] >= len(dishes)


# --------------------------------------------------------------------------- ETA
def expected_eta(me, restaurant, prep, speed=20):
    km = haversine_km(me["lat"], me["lng"], restaurant["lat"], restaurant["lng"])
    return prep + math.ceil(round(km / speed * 60, 9))


def test_dish_eta_is_prep_time_plus_travel_time(client, engine):
    h = new_user(client)
    me = client.get("/api/me", headers=h).json()
    result = search(client, h)
    for r in result["restaurants"][:5]:
        restaurant = rows(engine, "SELECT * FROM restaurants WHERE id = :i", i=r["restaurant_id"])[0]
        for d in r["matching_dishes"]:
            assert d["eta_minutes"] == expected_eta(me, restaurant, d["prep_minutes"])
        # The restaurant's ETA is its fastest matching dish. Only 5 dishes are shown, so check against the full menu.
        menu = client.get(f"/api/restaurants/{r['restaurant_id']}/menu", headers=h).json()
        assert r["eta_minutes"] == min(d["eta_minutes"] for d in menu["dishes"]) == menu["eta_minutes"]


def test_max_eta_filter_applies_to_prep_plus_travel(client, engine):
    h = new_user(client)
    everything = search(client, h)
    etas = sorted(d["eta_minutes"] for r in everything["restaurants"] for d in r["matching_dishes"])
    limit = etas[len(etas) // 2]
    within = search(client, h, max_eta=limit)
    seen = [d["eta_minutes"] for r in within["restaurants"] for d in r["matching_dishes"]]
    assert seen and max(seen) <= limit and all(r["eta_minutes"] <= limit for r in within["restaurants"])
    assert search(client, h, max_eta=1)["restaurants"] == []  # nothing is ready in a minute


def test_eta_follows_the_configured_speed_and_the_users_location(client_factory, engine):
    slow, fast = client_factory(travel_speed_kmh=10), client_factory(travel_speed_kmh=40)
    h_slow, h_fast = new_user(slow), new_user(fast)
    top_slow, top_fast = search(slow, h_slow)["restaurants"][0], search(fast, h_fast)["restaurants"][0]
    assert top_slow["restaurant_id"] == top_fast["restaurant_id"] and top_slow["eta_minutes"] > top_fast["eta_minutes"]

    me = fast.get("/api/me", headers=h_fast).json()
    before = {r["restaurant_id"]: r["distance_km"] for r in search(fast, h_fast)["restaurants"]}
    fast.patch("/api/me", headers=h_fast, json={"lat": me["lat"] + 0.05, "lng": me["lng"] + 0.05})
    after = {r["restaurant_id"]: r["distance_km"] for r in search(fast, h_fast)["restaurants"]}
    assert before != after  # moving changes every distance


# --------------------------------------------------------------------------- menu
def test_menu_of_a_restaurant_in_another_city_is_readable_but_not_deliverable(client, engine):
    mumbai = rows(engine, "SELECT id FROM restaurants WHERE city = 'Mumbai' AND is_open ORDER BY id LIMIT 1")[0]["id"]
    menu = client.get(f"/api/restaurants/{mumbai}/menu", headers=new_user(client, city="Pune")).json()
    assert menu["deliverable"] is False and menu["eta_minutes"] is None and menu["dishes"]
    assert all(d["eta_minutes"] is None for d in menu["dishes"])
    local = client.get(f"/api/restaurants/{mumbai}/menu", headers=new_user(client, city="Mumbai")).json()
    assert local["deliverable"] is True and all(isinstance(d["eta_minutes"], int) for d in local["dishes"])


def test_menu_of_a_closed_restaurant_says_so(client, engine):
    closed = rows(engine, "SELECT id FROM restaurants WHERE city = 'Pune' AND NOT is_open")[0]["id"]
    menu = client.get(f"/api/restaurants/{closed}/menu", headers=new_user(client)).json()
    assert menu["is_open"] is False and menu["dishes"]


def test_menu_filters_and_errors(client, engine):
    h = new_user(client)
    rid = pick(engine)["restaurant_id"]
    full = client.get(f"/api/restaurants/{rid}/menu", headers=h).json()
    assert [d["dish_id"] for d in full["dishes"]] == sorted(d["dish_id"] for d in full["dishes"]) and len(full["dishes"]) == 25
    prices = sorted(d["price"] for d in full["dishes"])
    cheap = client.get(f"/api/restaurants/{rid}/menu", headers=h, params={"max_price": prices[3]}).json()
    assert cheap["dishes"] and all(d["price"] <= prices[3] for d in cheap["dishes"]) and cheap["hidden_count"] == 0
    assert client.get("/api/restaurants/R999/menu", headers=h).status_code == 404
    assert client.get("/api/restaurants/R999/menu", headers=h).json()["detail"]["code"] == "NOT_FOUND"
    assert client.get("/api/restaurants/xyz/menu", headers=h).status_code == 422
