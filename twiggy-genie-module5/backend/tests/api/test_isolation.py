from tests.helpers import bearer, query, run_sql, signup


def two_users(client):
    a = signup(client, email="a@example.com", city="Pune", budget=100, diet="veg", allergens=["peanut"])
    b = signup(client, email="b@example.com", city="Delhi", budget=900, diet="nonveg", allergens=[])
    return a, b


def test_each_token_sees_only_its_own_profile(client):
    a, b = two_users(client)
    assert client.get("/api/me", headers=bearer(a["token"])).json()["email"] == "a@example.com"
    assert client.get("/api/me", headers=bearer(b["token"])).json()["email"] == "b@example.com"


def test_updating_one_user_never_touches_another(client):
    a, b = two_users(client)
    client.patch("/api/me", headers=bearer(a["token"]), json={"budget": 111, "diet": "jain", "allergens": ["soy"], "city": "Mumbai"})
    after = client.get("/api/me", headers=bearer(b["token"])).json()
    assert (after["budget"], after["diet"], after["allergens"], after["city"]) == (900, "nonveg", [], "Delhi")


def test_a_user_id_cannot_be_supplied_to_reach_someone_else(client):
    a, b = two_users(client)
    headers = bearer(a["token"])
    assert client.get("/api/me", params={"user_id": b["user"]["id"]}, headers=headers).json()["id"] == a["user"]["id"]
    assert client.patch("/api/me", headers=headers, json={"user_id": b["user"]["id"], "budget": 1}).status_code == 422
    assert client.patch("/api/me", headers=headers, json={"id": b["user"]["id"]}).status_code == 422
    assert client.get(f"/api/me/{b['user']['id']}", headers=headers).status_code == 404  # no such route exists


def test_logging_out_one_user_does_not_affect_another(client):
    a, b = two_users(client)
    client.post("/api/auth/logout", headers=bearer(a["token"]))
    assert client.get("/api/me", headers=bearer(b["token"])).status_code == 200


def test_mcp_tokens_belong_to_the_user_who_created_them(client, engine):
    a, b = two_users(client)
    client.post("/api/me/mcp-token", headers=bearer(a["token"]))
    owners = query(engine, "SELECT u.email FROM auth_tokens t JOIN users u ON u.id = t.user_id WHERE t.kind = 'mcp'")
    assert [o[0] for o in owners] == ["a@example.com"]


def test_deleting_a_user_invalidates_their_tokens_only(client, engine):
    a, b = two_users(client)
    run_sql(engine, "DELETE FROM users WHERE email = 'a@example.com'")
    assert client.get("/api/me", headers=bearer(a["token"])).status_code == 401
    assert client.get("/api/me", headers=bearer(b["token"])).status_code == 200
    assert query(engine, "SELECT count(*) FROM auth_tokens")[0][0] == 1


def test_eval_users_are_isolated_from_each_other_and_from_accounts(client, engine):
    a, _ = two_users(client)
    for diet in ("veg", "nonveg"):
        client.post("/api/eval/token", json={"diet": diet, "allergens": [], "city": "Pune", "budget": 500})
    assert query(engine, "SELECT count(*) FROM users WHERE kind = 'eval'")[0][0] == 2
    assert client.get("/api/me", headers=bearer(a["token"])).json()["email"] == "a@example.com"
