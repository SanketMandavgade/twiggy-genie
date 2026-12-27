import pytest

from tests.helpers import EVAL, authenticate_sync, bearer, query

MCP_KINDS = {"mcp", "eval"}


def test_contract_request_returns_exactly_a_token(client):
    response = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500})
    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["token"] and isinstance(body["token"], str) and len(body["token"]) > 20


def test_the_new_user_has_exactly_the_requested_profile(client, engine, test_url):
    profile = dict(diet="jain", allergens=["peanut", "dairy"], city="Pune", budget=450)
    token = client.post("/api/eval/token", json=profile).json()["token"]
    context = authenticate_sync(test_url, token, MCP_KINDS)  # what the MCP server will do with a bearer token
    user = context.user
    assert (user.diet, user.allergens, user.city, user.budget) == ("jain", ["dairy", "peanut"], "Pune", 450)
    assert user.kind == "eval" and user.email is None and user.password_hash is None


def test_address_is_clearly_labelled_as_simulated(client, test_url):
    token = client.post("/api/eval/token", json=EVAL).json()["token"]
    user = authenticate_sync(test_url, token, MCP_KINDS).user
    assert user.address == "Simulated address (eval user): city centre, Pune"
    assert user.location_source == "city_centre"


def test_every_call_creates_a_fresh_user(client, engine):
    first = client.post("/api/eval/token", json=EVAL).json()["token"]
    second = client.post("/api/eval/token", json=EVAL).json()["token"]
    assert first != second
    assert query(engine, "SELECT count(DISTINCT user_id), count(*) FROM auth_tokens")[0] == (2, 2)
    assert query(engine, "SELECT count(*) FROM users")[0][0] == 2


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_all_four_diets_are_accepted(client, diet):
    assert client.post("/api/eval/token", json={**EVAL, "diet": diet}).status_code == 200


def test_every_dataset_allergen_is_accepted(client, test_url):
    allergens = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"]
    token = client.post("/api/eval/token", json={**EVAL, "allergens": allergens}).json()["token"]
    assert sorted(authenticate_sync(test_url, token, MCP_KINDS).user.allergens) == sorted(allergens)


@pytest.mark.parametrize("sent, stored", [(["Peanuts"], ["peanut"]), (["nuts"], ["peanut", "tree_nut"]),
                                          (["peanut", "peanut"], ["peanut"]), (["tree nut"], ["tree_nut"])])
def test_allergen_spellings_are_normalized_safely(client, test_url, sent, stored):
    token = client.post("/api/eval/token", json={**EVAL, "allergens": sent}).json()["token"]
    assert authenticate_sync(test_url, token, MCP_KINDS).user.allergens == stored


def test_city_is_matched_case_insensitively(client, test_url):
    token = client.post("/api/eval/token", json={**EVAL, "city": " pune "}).json()["token"]
    assert authenticate_sync(test_url, token, MCP_KINDS).user.city == "Pune"


def test_allergens_may_be_omitted(client):
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Pune", "budget": 500}).status_code == 200


def test_extra_fields_are_ignored_not_fatal(client):
    assert client.post("/api/eval/token", json={**EVAL, "note": "hello"}).status_code == 200


@pytest.mark.parametrize("override", [dict(diet="keto"), dict(city="Atlantis"), dict(budget=0), dict(budget=-1),
                                      dict(allergens=["sesame"]), dict(allergens="peanut"), dict(budget="lots")])
def test_invalid_profiles_are_rejected_and_create_nothing(client, engine, override):
    assert client.post("/api/eval/token", json={**EVAL, **override}).status_code == 422
    assert query(engine, "SELECT count(*) FROM users")[0][0] == 0


@pytest.mark.parametrize("missing", ["diet", "city", "budget"])
def test_required_fields_are_required(client, missing):
    body = {k: v for k, v in EVAL.items() if k != missing}
    assert client.post("/api/eval/token", json=body).status_code == 422


def test_token_expires_after_the_configured_time(client_factory, engine):
    client = client_factory(eval_token_ttl_hours=2)
    client.post("/api/eval/token", json=EVAL)
    (hours,) = query(engine, "SELECT extract(epoch FROM expires_at - created_at) / 3600 FROM auth_tokens")[0]
    assert 1.99 < float(hours) < 2.01


def test_expired_and_revoked_eval_tokens_stop_working(client, engine, test_url):
    token = client.post("/api/eval/token", json=EVAL).json()["token"]
    assert authenticate_sync(test_url, token, MCP_KINDS) is not None
    engine_sql = "UPDATE auth_tokens SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day'"
    from tests.helpers import run_sql
    run_sql(engine, engine_sql)
    assert authenticate_sync(test_url, token, MCP_KINDS) is None
    run_sql(engine, "UPDATE auth_tokens SET created_at = now() - interval '1 hour', expires_at = now() + interval '1 day', revoked_at = now()")
    assert authenticate_sync(test_url, token, MCP_KINDS) is None


def test_eval_token_is_not_a_rest_credential(client):
    token = client.post("/api/eval/token", json=EVAL).json()["token"]
    assert client.get("/api/me", headers=bearer(token)).status_code == 401


def test_endpoint_can_be_switched_off(client_factory):
    assert client_factory(enable_eval_endpoint=False).post("/api/eval/token", json=EVAL).status_code == 404


def test_endpoint_is_rate_limited(client_factory):
    client = client_factory(eval_rate_limit=3)
    assert [client.post("/api/eval/token", json=EVAL).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_unknown_city_message_lists_the_real_cities(client):
    detail = client.post("/api/eval/token", json={**EVAL, "city": "Atlantis"}).json()["detail"]
    assert all(city in detail for city in ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"])
