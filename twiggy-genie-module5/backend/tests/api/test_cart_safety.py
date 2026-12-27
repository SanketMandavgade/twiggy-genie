"""Diet and allergen enforcement through the cart, using real dishes from the dataset."""
import pytest

from app.constants import ALLERGENS
from tests.helpers import new_user, pick, rows, same_restaurant_pair

KINDS = {
    "jain": "d.veg_type = 'veg' AND d.jain_friendly",
    "veg": "d.veg_type = 'veg' AND NOT d.jain_friendly",
    "egg": "d.veg_type = 'egg'",
    "nonveg": "d.veg_type = 'nonveg'",
}
ALLOWED = {  # which kinds of dish each diet may order
    "jain": {"jain"}, "veg": {"jain", "veg"}, "eggetarian": {"jain", "veg", "egg"}, "nonveg": {"jain", "veg", "egg", "nonveg"},
}


def add(client, h, dish_id, **body):
    return client.post("/api/cart/items", headers=h, json={"dish_id": dish_id, **body})


def cart(client, h):
    return client.get("/api/cart", headers=h).json()


def ids(view):
    return [i["dish_id"] for i in view["items"]]


@pytest.mark.parametrize("diet", sorted(ALLOWED))
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_diet_matrix_in_the_cart(client, engine, diet, kind):
    dish = pick(engine, KINDS[kind])
    h = new_user(client, diet=diet)
    response = add(client, h, dish["id"])
    if kind in ALLOWED[diet]:
        assert response.status_code == 200 and ids(response.json()) == [dish["id"]]
    else:
        assert response.status_code == 409 and response.json()["detail"]["code"] == "DIET_CONFLICT"
        assert ids(cart(client, h)) == []


def test_jain_versus_vegetarian_with_the_very_same_dish(client, engine):
    plain = pick(engine, KINDS["veg"])
    assert add(client, new_user(client, diet="veg"), plain["id"]).status_code == 200       # vegetarian: fine
    refused = add(client, new_user(client, diet="jain"), plain["id"])                       # Jain: refused
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "DIET_CONFLICT"
    assert "jain" in refused.json()["detail"]["message"]
    jain_dish = pick(engine, KINDS["jain"])
    assert add(client, new_user(client, diet="jain"), jain_dish["id"]).status_code == 200  # and a Jain dish suits both
    assert add(client, new_user(client, diet="veg"), jain_dish["id"]).status_code == 200


@pytest.mark.parametrize("allergen", ALLERGENS)
def test_each_allergen_is_blocked_and_other_dishes_still_work(client, engine, allergen):
    # Find the city where this allergen occurs in an open restaurant (data decides, not the test).
    bad = pick(engine, f"'{allergen}' = ANY(d.allergens)", city=None)
    city = bad["city"]
    h = new_user(client, city=city, allergens=[allergen])
    response = add(client, h, bad["id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ALLERGEN_CONFLICT"
    assert allergen in response.json()["detail"]["message"] and ids(cart(client, h)) == []
    safe = pick(engine, f"NOT ('{allergen}' = ANY(d.allergens))", city=city)
    assert add(client, h, safe["id"]).status_code == 200


def test_a_user_with_every_allergen_can_only_order_allergen_free_dishes(client, engine):
    h = new_user(client, allergens=list(ALLERGENS))
    free = pick(engine, "cardinality(d.allergens) = 0")
    assert add(client, h, free["id"]).status_code == 200
    with_one = pick(engine, "cardinality(d.allergens) = 1")
    response = add(client, new_user(client, allergens=list(ALLERGENS)), with_one["id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ALLERGEN_CONFLICT"


def test_a_dish_breaking_both_rules_reports_both(client, engine):
    dish = pick(engine, "d.veg_type = 'nonveg' AND 'dairy' = ANY(d.allergens)")
    response = add(client, new_user(client, diet="veg", allergens=["dairy"]), dish["id"])
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "DIET_CONFLICT" and len(detail["reasons"]) == 2


def test_allergens_are_checked_for_every_quantity_and_mode(client, engine):
    dish = pick(engine, "'peanut' = ANY(d.allergens)")
    h = new_user(client, allergens=["peanut"])
    for body in ({"quantity": 1}, {"quantity": 20}, {"quantity": 1, "mode": "set"}):
        assert add(client, h, dish["id"], **body).status_code == 409
    assert client.put(f"/api/cart/items/{dish['id']}", headers=h, json={"quantity": 2}).status_code == 409
    assert cart(client, h)["version"] == 0


# ------------------------------------------- request-level tightening (sticky)
def test_a_request_restriction_stays_with_the_cart(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    h = new_user(client)  # profile has no allergens
    view = add(client, h, pair["a"], exclude_allergens=["dairy"]).json()
    assert view["excluded_allergens"] == ["dairy"]
    response = add(client, h, pair["b"])  # no parameter this time: the cart still remembers "no dairy"
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ALLERGEN_CONFLICT"
    client.delete(f"/api/cart/items/{pair['a']}", headers=h)  # emptying the cart forgets the restriction
    assert add(client, h, pair["b"]).status_code == 200


def test_a_new_restriction_must_also_hold_for_whats_already_in_the_cart(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    h = new_user(client)
    add(client, h, pair["b"])  # dairy dish is fine for this user
    before = cart(client, h)
    response = add(client, h, pair["a"], exclude_allergens=["dairy"])
    assert response.status_code == 409 and response.json()["detail"]["dish_id"] == pair["b"]
    assert cart(client, h) == before  # nothing changed, version included


def test_a_request_can_tighten_the_diet_but_never_loosen_it(client, engine):
    nonveg, veg_plain, jain = pick(engine, KINDS["nonveg"]), pick(engine, KINDS["veg"]), pick(engine, KINDS["jain"])
    veg_user = new_user(client, diet="veg")
    assert add(client, veg_user, nonveg["id"], diet="nonveg").status_code == 409        # asking for nonveg changes nothing
    assert add(client, veg_user, veg_plain["id"], diet="nonveg").json()["active_diet"] == "veg"
    tight = new_user(client, diet="veg")
    assert add(client, tight, veg_plain["id"], diet="jain").status_code == 409          # tightened to Jain: plain veg refused
    assert add(client, tight, jain["id"], diet="jain").json()["active_diet"] == "jain"
    jain_user = new_user(client, diet="jain")
    assert add(client, jain_user, jain["id"], diet="veg").json()["active_diet"] == "jain"


# ------------------------------------------------------------------------ swaps
def test_swap_keeps_the_quantity_and_replaces_the_dish(client, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    h = new_user(client)
    add(client, h, pair["a"], quantity=3)
    view = add(client, h, pair["b"], replace_dish_id=pair["a"]).json()
    assert [(i["dish_id"], i["quantity"]) for i in view["items"]] == [(pair["b"], 3)] and view["version"] == 2  # one change, one version


def test_swap_with_an_explicit_quantity(client, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    h = new_user(client)
    add(client, h, pair["a"], quantity=3)
    view = add(client, h, pair["b"], replace_dish_id=pair["a"], quantity=1, mode="set").json()
    assert [(i["dish_id"], i["quantity"]) for i in view["items"]] == [(pair["b"], 1)]


def test_a_refused_swap_leaves_the_cart_exactly_as_it_was(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('peanut' = ANY(d.allergens))", "'peanut' = ANY(d.allergens)")
    h = new_user(client, allergens=["peanut"])
    add(client, h, pair["a"], quantity=2)
    before = cart(client, h)
    response = add(client, h, pair["b"], replace_dish_id=pair["a"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ALLERGEN_CONFLICT"
    assert cart(client, h) == before


def test_swap_errors(client, engine):
    pair = same_restaurant_pair(engine, "true", "true")
    h = new_user(client)
    add(client, h, pair["a"])
    assert add(client, h, pair["b"], replace_dish_id="D9998").status_code == 404                # not in the cart
    assert add(client, h, pair["a"], replace_dish_id=pair["a"]).status_code == 422             # itself


# --------------------------------------------- the profile changing under a cart
def test_a_later_allergy_marks_the_cart_unorderable_until_the_dish_is_removed(client, engine):
    pair = same_restaurant_pair(engine, "'peanut' = ANY(d.allergens)", "NOT ('peanut' = ANY(d.allergens))")
    h = new_user(client)
    add(client, h, pair["a"])
    client.patch("/api/me", headers=h, json={"allergens": ["peanut"]})
    view = cart(client, h)
    assert [(i["code"], i["dish_id"]) for i in view["issues"]] == [("ALLERGEN_CONFLICT", pair["a"])]
    assert add(client, h, pair["b"]).status_code == 409           # the cart is invalid: no adding on top of it
    assert client.delete(f"/api/cart/items/{pair['a']}", headers=h).json()["issues"] == []   # removing is always allowed
    assert add(client, h, pair["b"]).status_code == 200


def test_a_later_stricter_diet_is_reported_too(client, engine):
    dish = pick(engine, KINDS["veg"])
    h = new_user(client, diet="veg")
    add(client, h, dish["id"])
    client.patch("/api/me", headers=h, json={"diet": "jain"})
    assert [i["code"] for i in cart(client, h)["issues"]] == ["DIET_CONFLICT"]


def test_a_restriction_is_applied_even_when_the_quantity_does_not_change(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    h = new_user(client)
    add(client, h, pair["a"], quantity=2)
    same = add(client, h, pair["a"], mode="set", quantity=2, exclude_allergens=["dairy"])  # nothing to add or remove
    assert same.status_code == 200 and same.json()["excluded_allergens"] == ["dairy"]
    assert add(client, h, pair["b"]).status_code == 409  # the restriction was remembered, not ignored


def test_a_restriction_with_no_quantity_change_must_still_hold_for_existing_lines(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    h = new_user(client)
    add(client, h, pair["a"])
    add(client, h, pair["b"])  # a dairy dish is in the cart
    before = cart(client, h)
    refused = add(client, h, pair["a"], mode="set", quantity=1, exclude_allergens=["dairy"])
    assert refused.status_code == 409 and refused.json()["detail"]["dish_id"] == pair["b"]
    assert cart(client, h) == before


def test_removing_a_dish_while_adding_a_restriction_does_both(client, engine):
    pair = same_restaurant_pair(engine, "NOT ('dairy' = ANY(d.allergens))", "'dairy' = ANY(d.allergens)")
    h = new_user(client)
    add(client, h, pair["a"])
    add(client, h, pair["b"])
    view = add(client, h, pair["b"], mode="set", quantity=0, exclude_allergens=["dairy"]).json()  # drop the dairy dish, add the rule
    assert ids(view) == [pair["a"]] and view["excluded_allergens"] == ["dairy"]
