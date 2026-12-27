"""Normalise what people type into the dataset's closed vocabularies.

Anything that cannot be mapped is rejected, never guessed: a silently dropped
allergen would be a safety bug. The one deliberate over-approximation is
'nuts' -> peanut AND tree_nut, because wrongly excluding a dish is safe and
wrongly including one is not.
"""
from app.constants import ALLERGENS, DIETS
from app.domain.rules import stricter_diet

DIET_ALIASES = {
    "vegetarian": "veg", "non_veg": "nonveg", "non_vegetarian": "nonveg", "nonvegetarian": "nonveg",
}
ALLERGEN_ALIASES = {
    "peanuts": ["peanut"], "groundnut": ["peanut"], "groundnuts": ["peanut"],
    "tree_nuts": ["tree_nut"], "treenut": ["tree_nut"], "treenuts": ["tree_nut"],
    "nuts": ["peanut", "tree_nut"], "nut": ["peanut", "tree_nut"],
    "eggs": ["egg"], "shellfishes": ["shellfish"],
}


def _key(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def normalize_diet(value: str) -> str:
    key = _key(value)
    key = DIET_ALIASES.get(key, key)
    if key not in DIETS:
        raise ValueError(f"diet must be one of {', '.join(DIETS)}")
    return key


def normalize_allergens(values: list[str]) -> list[str]:
    found: set[str] = set()
    for raw in values:
        key = _key(raw)
        mapped = ALLERGEN_ALIASES.get(key, [key])
        for item in mapped:
            if item not in ALLERGENS:
                raise ValueError(f"unknown allergen {raw!r}; allowed: {', '.join(ALLERGENS)}")
        found.update(mapped)
    return sorted(found)  # sorted + de-duplicated: the stored form is deterministic


def tighten_request(diet: str | None, veg: bool, exclude_allergens: list[str]) -> tuple[str | None, list[str]]:
    """Turn the optional restriction parameters of a request into (extra diet, extra allergens).
    They can only tighten what the user's own profile already requires. Raises ValueError for unknown values."""
    request_diet = normalize_diet(diet) if diet else None
    allergens = normalize_allergens(exclude_allergens)
    if veg:
        request_diet = stricter_diet(request_diet, "veg")
    return request_diet, allergens
