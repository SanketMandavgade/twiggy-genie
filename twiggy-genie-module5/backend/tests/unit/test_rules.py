import json

import pytest

from app.config import get_settings
from app.constants import ALLERGENS
from app.domain.rules import (
    ALLERGEN_CONFLICT, DIET_CONFLICT, DIET_STRICTNESS, UNVERIFIABLE, Constraints, check_dish, effective_constraints,
    stricter_diet,
)


def dish(veg_type="veg", jain=False, allergens=()):
    return {"veg_type": veg_type, "jain_friendly": jain, "allergens": list(allergens)}


def allowed(d, diet="nonveg", allergens=()):
    return check_dish(d, Constraints(diet, frozenset(allergens))) == []


def codes(d, diet="nonveg", allergens=()):
    return {v.code for v in check_dish(d, Constraints(diet, frozenset(allergens)))}


JAIN = dish("veg", jain=True)
VEG = dish("veg")
EGG = dish("egg", allergens=["egg"])
NONVEG = dish("nonveg")


# ------------------------------------------------------------------- diets
@pytest.mark.parametrize("diet, permitted", [
    ("jain", {"jain"}),
    ("veg", {"jain", "veg"}),
    ("eggetarian", {"jain", "veg", "egg"}),
    ("nonveg", {"jain", "veg", "egg", "nonveg"}),
])
def test_diet_matrix(diet, permitted):
    dishes = {"jain": JAIN, "veg": VEG, "egg": EGG, "nonveg": NONVEG}
    assert {name for name, d in dishes.items() if allowed(d, diet)} == permitted


def test_jain_is_not_the_same_as_vegetarian():
    assert allowed(VEG, "veg") and not allowed(VEG, "jain")  # an ordinary vegetarian dish is refused to a Jain user
    assert codes(VEG, "jain") == {DIET_CONFLICT}
    assert allowed(JAIN, "jain") and allowed(JAIN, "veg")  # but a Jain dish suits everyone vegetarian


@pytest.mark.parametrize("flag", [False, None, 1, "true", "yes", 0])
def test_jain_needs_the_flag_to_be_exactly_true(flag):
    assert not allowed(dish("veg", jain=flag), "jain")


def test_a_non_veg_dish_flagged_jain_is_still_refused_to_jain_and_veg():
    odd = dish("nonveg", jain=True)  # contradictory data: the diet type wins
    assert not allowed(odd, "jain") and not allowed(odd, "veg") and not allowed(odd, "eggetarian")


@pytest.mark.parametrize("diet, ok", [("jain", False), ("veg", False), ("eggetarian", True), ("nonveg", True)])
def test_veg_dish_that_lists_egg_is_contradictory_so_strict_diets_refuse_it(diet, ok):
    assert allowed(dish("veg", allergens=["egg"]), diet) is ok


@pytest.mark.parametrize("diet, ok", [("jain", False), ("veg", False), ("eggetarian", False), ("nonveg", True)])
def test_veg_dish_that_lists_shellfish_is_refused_to_every_vegetarian(diet, ok):
    assert allowed(dish("veg", allergens=["shellfish"]), diet) is ok


# --------------------------------------------------------------- allergens
@pytest.mark.parametrize("allergen", ALLERGENS)
def test_each_allergen_blocks_a_dish_that_contains_it(allergen):
    d = dish("nonveg", allergens=[allergen])
    assert codes(d, "nonveg", [allergen]) == {ALLERGEN_CONFLICT}
    other = next(a for a in ALLERGENS if a != allergen)
    assert allowed(d, "nonveg", [other])


def test_allergen_free_dish_passes_and_no_restrictions_pass_everything():
    assert allowed(dish("nonveg"), "nonveg", ALLERGENS)
    assert allowed(dish("nonveg", allergens=list(ALLERGENS)), "nonveg", [])


def test_one_shared_allergen_among_many_is_enough_to_block():
    d = dish("veg", allergens=["dairy", "gluten", "tree_nut"])
    assert codes(d, "veg", ["soy", "tree_nut"]) == {ALLERGEN_CONFLICT}
    assert "tree_nut" in check_dish(d, Constraints("veg", frozenset({"tree_nut"})))[0].message


def test_diet_and_allergen_problems_are_both_reported():
    d = dish("nonveg", allergens=["peanut"])
    assert codes(d, "veg", ["peanut"]) == {DIET_CONFLICT, ALLERGEN_CONFLICT}


# -------------------------------------------------------------- fail closed
@pytest.mark.parametrize("bad", [
    {"veg_type": None, "jain_friendly": True, "allergens": []},
    {"veg_type": "vegan", "jain_friendly": True, "allergens": []},
    {"jain_friendly": True, "allergens": []},                                  # veg_type missing
    {"veg_type": "veg", "jain_friendly": True},                                # allergens missing
    {"veg_type": "veg", "jain_friendly": True, "allergens": None},
    {"veg_type": "veg", "jain_friendly": True, "allergens": "peanut"},         # a string is not a list
    {"veg_type": "veg", "jain_friendly": True, "allergens": ["sesame"]},       # outside the vocabulary
    {"veg_type": "veg", "jain_friendly": True, "allergens": ["Peanut"]},       # wrong case is not recognised
    {},
])
@pytest.mark.parametrize("diet", sorted(DIET_STRICTNESS))
def test_dishes_with_unusable_data_are_refused_to_everyone(bad, diet):
    # Even for 'nonveg' with no allergens: if we cannot read the dish, we do not serve it.
    assert codes(bad, diet, []) == {UNVERIFIABLE}


def test_constraints_reject_unknown_values():
    with pytest.raises(ValueError):
        Constraints("vegan", frozenset())
    with pytest.raises(ValueError):
        Constraints("veg", frozenset({"sesame"}))


# ------------------------------------------------- tightening, never loosening
def test_stricter_diet_always_returns_the_stricter_one():
    for a in DIET_STRICTNESS:
        for b in DIET_STRICTNESS:
            assert DIET_STRICTNESS[stricter_diet(a, b)] == min(DIET_STRICTNESS[a], DIET_STRICTNESS[b])
    assert stricter_diet(None, "veg") == "veg" and stricter_diet("jain", None) == "jain" and stricter_diet(None, None) is None


@pytest.mark.parametrize("profile, request_diet, expected", [
    ("jain", "nonveg", "jain"), ("jain", "veg", "jain"), ("veg", "eggetarian", "veg"), ("veg", "jain", "jain"),
    ("nonveg", "veg", "veg"), ("nonveg", "eggetarian", "eggetarian"), ("eggetarian", "veg", "veg"),
])
def test_a_request_can_tighten_the_diet_but_never_loosen_it(profile, request_diet, expected):
    assert effective_constraints(diet=profile, allergens=[], request_diet=request_diet).diet == expected


def test_profile_cart_and_request_allergens_are_all_applied():
    c = effective_constraints(diet="nonveg", allergens=["peanut"], cart_allergens=["soy"], request_allergens=["egg"],
                              cart_diet="veg", request_diet="jain")
    assert c.allergens == {"peanut", "soy", "egg"} and c.diet == "jain"


# ---------------------------------- the real dataset against an independent oracle
def oracle(d, diet, allergens):
    """A second, deliberately different statement of the rules, written from the challenge text."""
    if set(d["allergens"]) & set(allergens):
        return False
    return {"nonveg": True, "eggetarian": d["veg_type"] in {"veg", "egg"}, "veg": d["veg_type"] == "veg",
            "jain": d["veg_type"] == "veg" and d["jain_friendly"]}[diet]


def test_every_real_dish_agrees_with_the_independent_oracle():
    dishes = json.loads((get_settings().data_dir / "dishes.json").read_text())
    allergen_sets = [[]] + [[a] for a in ALLERGENS] + [["peanut", "tree_nut"], ["dairy", "gluten", "soy"], list(ALLERGENS)]
    checked = 0
    for diet in DIET_STRICTNESS:
        for allergens in allergen_sets:
            c = Constraints(diet, frozenset(allergens))
            for d in dishes:
                assert (check_dish(d, c) == []) == oracle(d, diet, allergens), (d["id"], diet, allergens)
                checked += 1
    assert checked == 3000 * 4 * len(allergen_sets)
