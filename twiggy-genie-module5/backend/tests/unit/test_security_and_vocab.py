import asyncio

import pytest

from app.domain.geo import haversine_km
from app.domain.vocab import normalize_allergens, normalize_diet
from app.ratelimit import RateLimiter
from app.security import hash_password, hash_token, new_token, verify_password


def test_tokens_are_long_unique_and_prefixed():
    tokens = {new_token() for _ in range(1000)}
    assert len(tokens) == 1000 and all(t.startswith("tg_") and len(t) >= 46 for t in tokens)


def test_token_hash_is_deterministic_hex_and_differs_from_the_token():
    token = new_token()
    assert hash_token(token) == hash_token(token) != token
    assert len(hash_token(token)) == 64 and int(hash_token(token), 16) >= 0
    assert hash_token(token) != hash_token(token + "x")


def test_password_hash_verifies_only_the_right_password():
    stored = asyncio.run(hash_password("correct horse"))
    assert stored.startswith("$argon2id$")
    assert asyncio.run(verify_password(stored, "correct horse")) is True
    assert asyncio.run(verify_password(stored, "Correct horse")) is False
    assert asyncio.run(verify_password(stored, "")) is False


def test_same_password_hashes_differently_each_time():
    assert asyncio.run(hash_password("same password")) != asyncio.run(hash_password("same password"))


def test_unknown_account_never_verifies_even_with_the_dummy_hash_password():
    assert asyncio.run(verify_password(None, "timing-equaliser-not-a-real-password")) is False


@pytest.mark.parametrize("given, expected", [("veg", "veg"), (" Jain ", "jain"), ("NONVEG", "nonveg"), ("Non-Veg", "nonveg"),
                                             ("non veg", "nonveg"), ("vegetarian", "veg"), ("eggetarian", "eggetarian")])
def test_diet_spellings(given, expected):
    assert normalize_diet(given) == expected


@pytest.mark.parametrize("bad", ["vegan", "", "keto", "jainn"])
def test_unknown_diets_are_rejected(bad):
    with pytest.raises(ValueError):
        normalize_diet(bad)


def test_jain_is_never_converted_to_veg():
    assert normalize_diet("jain") == "jain" != normalize_diet("veg")


@pytest.mark.parametrize("given, expected", [(["Peanuts"], ["peanut"]), (["nuts"], ["peanut", "tree_nut"]),
                                             (["Tree-Nuts"], ["tree_nut"]), ([], []), (["soy", "dairy", "soy"], ["dairy", "soy"])])
def test_allergen_normalisation(given, expected):
    assert normalize_allergens(given) == expected


@pytest.mark.parametrize("bad", [["sesame"], ["peanut", "fish"], [""], ["milk"]])
def test_unknown_allergens_are_rejected_never_dropped(bad):
    with pytest.raises(ValueError):
        normalize_allergens(bad)


def test_haversine_known_distances():
    assert haversine_km(0, 0, 0, 1) == pytest.approx(111.195, abs=0.01)
    assert haversine_km(18.5204, 73.8567, 18.5204, 73.8567) == 0
    assert haversine_km(18.5204, 73.8567, 19.0760, 72.8777) == pytest.approx(120, abs=3)  # Pune to Mumbai, straight line


def test_rate_limiter_blocks_then_recovers():
    now = [0.0]
    limiter = RateLimiter(limit=2, window_seconds=60, clock=lambda: now[0])
    assert [limiter.allow("ip")] + [limiter.allow("ip")] == [True, True]
    assert limiter.allow("ip") is False and limiter.allow("other") is True  # per key
    now[0] = 61
    assert limiter.allow("ip") is True
