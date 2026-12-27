import pytest

from tests.helpers import SIGNUP, bearer, query, signup


def centre(engine, city: str) -> tuple[float, float]:
    return tuple(map(float, query(engine, "SELECT avg(lat), avg(lng) FROM restaurants WHERE city = :c", c=city)[0]))


@pytest.fixture
def me(client):
    token = signup(client)["token"]
    return client, bearer(token)


def test_get_profile_returns_own_data(me):
    client, headers = me
    body = client.get("/api/me", headers=headers).json()
    assert (body["diet"], body["allergens"], body["city"], body["budget"]) == ("veg", ["peanut"], "Pune", 500)
    assert body["location_source"] == "city_centre" and body["address"].startswith("Simulated address")


def test_signup_location_is_the_mean_of_the_cities_restaurants(me, engine):
    client, headers = me
    body = client.get("/api/me", headers=headers).json()
    assert (body["lat"], body["lng"]) == pytest.approx(centre(engine, "Pune"))


def test_patch_updates_only_the_fields_sent(me):
    client, headers = me
    response = client.patch("/api/me", headers=headers, json={"budget": 900, "allergens": ["Tree Nuts", "soy"]})
    assert response.status_code == 200
    body = client.get("/api/me", headers=headers).json()
    assert body["budget"] == 900 and body["allergens"] == ["soy", "tree_nut"]
    assert body["diet"] == "veg" and body["city"] == "Pune"  # untouched


def test_jain_is_stored_as_jain_not_as_veg(me):
    client, headers = me
    client.patch("/api/me", headers=headers, json={"diet": "Jain"})
    assert client.get("/api/me", headers=headers).json()["diet"] == "jain"


def test_address_text_can_change_without_touching_coordinates(me):
    client, headers = me
    before = client.get("/api/me", headers=headers).json()
    after = client.patch("/api/me", headers=headers, json={"address": "12 Test Lane, Kothrud"}).json()
    assert after["address"] == "12 Test Lane, Kothrud"
    assert (after["lat"], after["lng"], after["location_source"]) == (before["lat"], before["lng"], "city_centre")


def test_user_supplied_coordinates_are_marked_as_the_users(me, engine):
    client, headers = me
    lat, lng = centre(engine, "Pune")
    body = client.patch("/api/me", headers=headers, json={"lat": lat + 0.01, "lng": lng + 0.01}).json()
    assert (body["lat"], body["lng"], body["location_source"]) == (lat + 0.01, lng + 0.01, "user")


def test_coordinates_in_another_city_are_rejected(me, engine):
    client, headers = me
    before = client.get("/api/me", headers=headers).json()
    lat, lng = centre(engine, "Mumbai")
    response = client.patch("/api/me", headers=headers, json={"lat": lat, "lng": lng})
    assert response.status_code == 422 and "km" in response.json()["detail"]
    assert client.get("/api/me", headers=headers).json() == before


def test_lat_without_lng_is_rejected(me):
    client, headers = me
    assert client.patch("/api/me", headers=headers, json={"lat": 18.5}).status_code == 422


def test_changing_city_moves_the_location_to_the_new_city(me, engine):
    client, headers = me
    body = client.patch("/api/me", headers=headers, json={"city": "mumbai"}).json()
    assert body["city"] == "Mumbai" and body["location_source"] == "city_centre"
    assert (body["lat"], body["lng"]) == pytest.approx(centre(engine, "Mumbai"))
    assert body["address"] == "Simulated address: city centre, Mumbai"


def test_unknown_city_is_rejected_and_nothing_changes(me):
    client, headers = me
    before = client.get("/api/me", headers=headers).json()
    assert client.patch("/api/me", headers=headers, json={"city": "Atlantis", "budget": 1}).status_code == 422
    assert client.get("/api/me", headers=headers).json() == before


@pytest.mark.parametrize("field, value", [
    ("id", "00000000-0000-0000-0000-000000000000"), ("kind", "eval"), ("email", "x@example.com"),
    ("password", "newpassword123"), ("password_hash", "x"), ("location_source", "user"), ("created_at", "2020-01-01"),
])
def test_fields_a_user_must_not_set_are_rejected(me, field, value):
    client, headers = me
    before = client.get("/api/me", headers=headers).json()
    assert client.patch("/api/me", headers=headers, json={field: value}).status_code == 422
    assert client.get("/api/me", headers=headers).json() == before


@pytest.mark.parametrize("body", [{"budget": None}, {"diet": None}, {"allergens": None}, {"city": None},
                                  {"budget": 0}, {"diet": "keto"}, {"allergens": ["sesame"]}, {"address": "ab"}])
def test_invalid_profile_values_are_rejected(me, body):
    client, headers = me
    assert client.patch("/api/me", headers=headers, json=body).status_code == 422


def test_empty_patch_changes_nothing(me):
    client, headers = me
    before = client.get("/api/me", headers=headers).json()
    assert client.patch("/api/me", headers=headers, json={}).json() == before


def test_profile_requires_authentication(client):
    assert client.patch("/api/me", json={"budget": 5}).status_code == 401
