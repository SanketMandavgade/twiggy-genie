import hashlib
from datetime import timedelta

import pytest

from tests.helpers import SIGNUP, authenticate_sync, bearer, query, run_sql, signup


def test_signup_returns_a_token_and_a_profile_without_secrets(client):
    response = client.post("/api/auth/signup", json=SIGNUP)
    assert response.status_code == 201
    body = response.json()
    assert body["token"].startswith("tg_") and body["token_type"] == "bearer"
    assert body["user"]["email"] == "asha@example.com"  # stored lower-case
    assert body["user"]["diet"] == "veg" and body["user"]["allergens"] == ["peanut"]
    assert "password" not in response.text and "argon2" not in response.text


def test_password_is_stored_as_an_argon2id_hash_not_plaintext(client, engine):
    signup(client)
    (stored,) = query(engine, "SELECT password_hash FROM users")[0]
    assert stored.startswith("$argon2id$") and SIGNUP["password"] not in stored


def test_only_the_hash_of_a_token_is_stored(client, engine):
    token = signup(client)["token"]
    rows = query(engine, "SELECT token_hash FROM auth_tokens")
    assert [r[0] for r in rows] == [hashlib.sha256(token.encode()).hexdigest()]
    assert query(engine, "SELECT count(*) FROM auth_tokens WHERE token_hash = :t", t=token)[0][0] == 0


def test_duplicate_email_is_rejected_whatever_the_case(client, engine):
    signup(client)
    again = client.post("/api/auth/signup", json={**SIGNUP, "email": "ASHA@example.COM"})
    assert again.status_code == 409
    assert query(engine, "SELECT count(*) FROM users")[0][0] == 1


@pytest.mark.parametrize("override", [
    dict(email="not-an-email"), dict(password="short"), dict(password="x" * 129), dict(diet="keto"),
    dict(allergens=["sesame"]), dict(budget=0), dict(budget=-5), dict(budget="500"), dict(budget=True),
    dict(budget=500.5), dict(budget=2_000_000), dict(city="Atlantis"), dict(kind="eval"), dict(id="x"),
])
def test_invalid_signups_are_rejected(client, engine, override):
    response = client.post("/api/auth/signup", json={**SIGNUP, **override})
    assert response.status_code == 422
    assert query(engine, "SELECT count(*) FROM users")[0][0] == 0


def test_missing_required_field_is_rejected(client):
    body = {k: v for k, v in SIGNUP.items() if k != "city"}
    assert client.post("/api/auth/signup", json=body).status_code == 422


def test_login_works_and_ignores_email_case(client):
    signup(client)
    response = client.post("/api/auth/login", json={"email": "ASHA@example.com", "password": SIGNUP["password"]})
    assert response.status_code == 200
    token = response.json()["token"]
    assert client.get("/api/me", headers=bearer(token)).json()["email"] == "asha@example.com"


def test_wrong_password_and_unknown_email_look_identical(client):
    signup(client)
    wrong = client.post("/api/auth/login", json={"email": SIGNUP["email"], "password": "wrong password!"})
    unknown = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong password!"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"},
                                     {"Authorization": "Bearer tg_not_a_real_token"}, {"Authorization": "Bearer " + "a" * 500}])
def test_protected_route_rejects_missing_or_bad_tokens(client, headers):
    response = client.get("/api/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_expired_token_is_rejected(client, engine):
    token = signup(client)["token"]
    assert client.get("/api/me", headers=bearer(token)).status_code == 200
    run_sql(engine, "UPDATE auth_tokens SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day'")
    assert client.get("/api/me", headers=bearer(token)).status_code == 401


def test_logout_revokes_only_that_token(client):
    signup(client)
    login = lambda: client.post("/api/auth/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]}).json()["token"]  # noqa: E731
    first, second = login(), login()
    assert client.post("/api/auth/logout", headers=bearer(first)).status_code == 204
    assert client.get("/api/me", headers=bearer(first)).status_code == 401
    assert client.get("/api/me", headers=bearer(second)).status_code == 200
    assert client.post("/api/auth/logout", headers=bearer(first)).status_code == 401  # already revoked


def test_token_ttls_follow_settings(client_factory, engine):
    client = client_factory(web_token_ttl_days=3)
    signup(client)
    (hours,) = query(engine, "SELECT extract(epoch FROM expires_at - created_at) / 3600 FROM auth_tokens")[0]
    assert 71.9 < float(hours) < 72.1


def test_token_kinds_have_separate_audiences(client, engine, test_url):
    web = signup(client)["token"]
    mcp = client.post("/api/me/mcp-token", headers=bearer(web))
    assert mcp.status_code == 201
    eval_token = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}).json()["token"]

    # REST accepts web tokens only ...
    assert client.get("/api/me", headers=bearer(web)).status_code == 200
    assert client.get("/api/me", headers=bearer(mcp.json()["token"])).status_code == 401
    assert client.get("/api/me", headers=bearer(eval_token)).status_code == 401
    # ... and the MCP side (Module 5 will call this same function) accepts mcp and eval tokens only.
    assert authenticate_sync(test_url, mcp.json()["token"], {"mcp", "eval"}) is not None
    assert authenticate_sync(test_url, eval_token, {"mcp", "eval"}) is not None
    assert authenticate_sync(test_url, web, {"mcp", "eval"}) is None
    (hours,) = query(engine, "SELECT extract(epoch FROM expires_at - created_at) / 86400 FROM auth_tokens WHERE kind = 'mcp'")[0]
    assert 29.9 < float(hours) < 30.1


def test_login_is_rate_limited(client_factory):
    client = client_factory(login_rate_limit=3)
    bad = {"email": "x@example.com", "password": "whatever123"}
    assert [client.post("/api/auth/login", json=bad).status_code for _ in range(3)] == [401, 401, 401]
    blocked = client.post("/api/auth/login", json=bad)
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"


def test_signup_is_rate_limited(client_factory):
    client = client_factory(signup_rate_limit=2)
    codes = [client.post("/api/auth/signup", json={**SIGNUP, "email": f"u{i}@example.com"}).status_code for i in range(3)]
    assert codes == [201, 201, 429]
