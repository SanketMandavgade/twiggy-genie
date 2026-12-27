"""The safety rules. Pure functions, no database, no HTTP: this is the single place that decides
whether a dish is allowed for a person. Search, menus, the cart (and later preview and place_order)
all call check_dish(), so the rules cannot drift apart.

Fail closed: if a dish's data is missing or unrecognised, the dish is NOT allowed.
"""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.constants import ALLERGENS, DIETS, VEG_TYPES

# Lower number = stricter. Jain is stricter than ordinary vegetarian, which is stricter than eggetarian.
DIET_STRICTNESS = {"jain": 0, "veg": 1, "eggetarian": 2, "nonveg": 3}
assert set(DIET_STRICTNESS) == set(DIETS)

DIET_CONFLICT = "DIET_CONFLICT"
ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
UNVERIFIABLE = "UNVERIFIABLE_DISH_DATA"


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


@dataclass(frozen=True)
class Constraints:
    diet: str
    allergens: frozenset[str]

    def __post_init__(self):
        if self.diet not in DIET_STRICTNESS:
            raise ValueError(f"unknown diet {self.diet!r}")
        unknown = self.allergens - set(ALLERGENS)
        if unknown:
            raise ValueError(f"unknown allergen(s) {sorted(unknown)}")


def stricter_diet(a: str | None, b: str | None) -> str | None:
    """The stricter of two diets; None means 'no opinion'. A request can tighten a diet, never loosen it."""
    if a is None or b is None:
        return a or b
    return a if DIET_STRICTNESS[a] <= DIET_STRICTNESS[b] else b


def effective_constraints(*, diet: str, allergens: Iterable[str], cart_diet: str | None = None,
                          cart_allergens: Iterable[str] = (), request_diet: str | None = None,
                          request_allergens: Iterable[str] = ()) -> Constraints:
    """Profile, then whatever the cart has already been tightened to, then this request: strictest wins."""
    return Constraints(
        diet=stricter_diet(stricter_diet(diet, cart_diet), request_diet),
        allergens=frozenset(allergens) | frozenset(cart_allergens) | frozenset(request_allergens),
    )


def check_dish(dish: Mapping, constraints: Constraints) -> list[Violation]:
    """Why this dish is not allowed, or [] if it is. Needs veg_type, jain_friendly and allergens."""
    veg_type, allergens, jain = dish.get("veg_type"), dish.get("allergens"), dish.get("jain_friendly")

    # 1. Fail closed on data we cannot interpret.
    if veg_type not in VEG_TYPES:
        return [Violation(UNVERIFIABLE, "dish diet type is missing or unrecognised")]
    if not isinstance(allergens, (list, tuple, set, frozenset)) or not set(allergens) <= set(ALLERGENS):
        return [Violation(UNVERIFIABLE, "dish allergen data is missing or unrecognised")]
    allergens = set(allergens)

    violations: list[Violation] = []

    # 2. Diet. A dish labelled veg that lists egg or shellfish is contradictory, so veg and Jain refuse it.
    diet = constraints.diet
    contradictory_for_veg = bool({"egg", "shellfish"} & allergens)
    allowed = {
        "nonveg": True,
        "eggetarian": veg_type in ("veg", "egg") and "shellfish" not in allergens,
        "veg": veg_type == "veg" and not contradictory_for_veg,
        "jain": veg_type == "veg" and jain is True and not contradictory_for_veg,  # veg is NOT enough for Jain
    }[diet]
    if not allowed:
        violations.append(Violation(DIET_CONFLICT, f"not suitable for a {diet} diet"))

    # 3. Allergens.
    clash = sorted(allergens & constraints.allergens)
    if clash:
        violations.append(Violation(ALLERGEN_CONFLICT, f"contains {', '.join(clash)}"))
    return violations
