import json
from datetime import timedelta

import httpx
import pytest

from tests.helpers import rows, run_sql
from tests.mcp.conftest import FakeClock, running_server

LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


# ----------------------------------------------------------- authentication
def test_no_token_is_refused_with_a_bearer_challenge(mcp):
    for response in (mcp.post(LIST), httpx.get(mcp.url)):
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer tg_not_a_real_token", "Bearer " + "a" * 500, "bearer"])
def test_bad_authorization_headers_are_refused(mcp, header):
    assert mcp.post(LIST, authorization=header).status_code == 401


def test_eval_and_mcp_tokens_are_accepted(mcp):
    web = mcp.web_user("a@example.com")
    for token in (mcp.eval_token(), mcp.mcp_token_for(web)):
        assert mcp.post(LIST, token).status_code == 200


def test_a_web_session_token_is_not_an_mcp_credential(mcp):
    assert mcp.post(LIST, mcp.web_user("a@example.com")).status_code == 401


def test_an_expired_token_stops_working(mcp, engine):
    token = mcp.eval_token()
    assert mcp.post(LIST, token).status_code == 200
    run_sql(engine, "UPDATE auth_tokens SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day'")
    assert mcp.post(LIST, token).status_code == 401


def test_a_revoked_token_stops_working_on_the_very_next_call(mcp, engine):
    token = mcp.eval_token()
    assert not mcp.call(token, "view_cart").is_error
    run_sql(engine, "UPDATE auth_tokens SET revoked_at = now()")
    assert mcp.post(LIST, token).status_code == 401


def test_a_user_deleted_mid_flight_cannot_act(mcp, engine):
    token = mcp.eval_token()
    run_sql(engine, "DELETE FROM users")
    assert mcp.post(LIST, token).status_code == 401  # the token went with the user


def test_every_tool_call_needs_authentication_not_just_listing(mcp):
    for name in ("view_cart", "search_restaurants"):
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": {}}}
        assert mcp.post(body).status_code == 401


# ------------------------------------------------------------------ transport
def test_the_endpoint_is_exactly_slash_mcp_with_no_redirect(mcp):
    token = mcp.eval_token()
    response = httpx.post(mcp.url, json=LIST, follow_redirects=False,
                          headers={"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"})
    assert response.status_code == 200


def test_rest_routes_and_mcp_share_one_server(mcp):
    assert httpx.get(mcp.base_url + "/health").json() == {"status": "ok"}
    assert httpx.get(mcp.base_url + "/no/such/route").status_code == 404
    assert httpx.get(mcp.base_url + "/docs").status_code == 200


def test_a_foreign_host_header_is_refused(mcp):
    token = mcp.eval_token()
    assert mcp.post(LIST, token, host="evil.example").status_code in (400, 403, 421)


def test_a_foreign_origin_header_is_refused(mcp):
    token = mcp.eval_token()
    assert mcp.post(LIST, token, origin="https://evil.example").status_code in (400, 403)


def test_the_configured_public_host_is_allowed(test_url):
    with running_server(test_url, FakeClock(), public_base_url="https://twiggy.example.com") as base:
        token = httpx.post(base + "/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}).json()["token"]
        headers = {"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"}
        assert httpx.post(base + "/mcp", json=LIST, headers={**headers, "host": "twiggy.example.com"}).status_code == 200
        assert httpx.post(base + "/mcp", json=LIST, headers={**headers, "host": "other.example.com"}).status_code in (400, 403, 421)


def test_the_server_keeps_no_session_between_requests(mcp):
    token = mcp.eval_token()
    first = mcp.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token)
    assert first.status_code == 200 and "mcp-session-id" not in {k.lower() for k in first.headers}


def test_oauth_metadata_does_not_leak_anything_user_specific(mcp):
    response = httpx.get(mcp.base_url + "/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200 and "tg_" not in response.text


# --------------------------------------------------------------------- schemas
READ_ONLY = {"search_restaurants", "get_menu", "view_cart", "track_order"}


def test_exactly_the_eight_required_tools_with_exact_names(mcp):
    tools = mcp.tools(mcp.eval_token())
    assert sorted(t.name for t in tools) == sorted([
        "search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"])
    assert len(tools) == 8


def test_every_tool_has_typed_input_and_output_schemas(mcp):
    for tool in mcp.tools(mcp.eval_token()):
        assert tool.description and len(tool.description) > 40, tool.name
        assert tool.input_schema["type"] == "object" and tool.input_schema.get("additionalProperties") is False, tool.name
        assert tool.output_schema and tool.output_schema["type"] == "object" and tool.output_schema["properties"], tool.name
        assert "user_id" not in json.dumps(tool.input_schema)  # identity comes only from the token


def test_required_arguments_and_constraints_are_declared(mcp):
    schemas = {t.name: t.input_schema for t in mcp.tools(mcp.eval_token())}
    assert schemas["add_to_cart"]["required"] == ["dish_id"]
    assert schemas["get_menu"]["required"] == ["restaurant_id"]
    assert schemas["place_order"]["required"] == ["confirmation_id"]
    assert schemas["track_order"]["required"] == ["order_id"] and schemas["cancel_order"]["required"] == ["order_id"]
    assert not schemas["view_cart"].get("required") and not schemas["preview_order"].get("required")
    props = schemas["add_to_cart"]["properties"]
    assert props["dish_id"]["pattern"] == r"^D\d{4}$" and props["mode"]["pattern"] == "^(add|set)$"
    assert schemas["search_restaurants"]["properties"]["limit"]["maximum"] == 20
    assert schemas["track_order"]["properties"]["order_id"]["format"] == "uuid"


def test_tool_annotations_tell_clients_which_tools_change_things(mcp):
    for tool in mcp.tools(mcp.eval_token()):
        hints = tool.annotations
        assert hints is not None, tool.name
        assert bool(hints.read_only_hint) is (tool.name in READ_ONLY), tool.name
    cancel = next(t for t in mcp.tools(mcp.eval_token()) if t.name == "cancel_order")
    assert cancel.annotations.destructive_hint is True


# ------------------------------------------------ unknown and invalid arguments
CALLS = [("search_restaurants", {}), ("get_menu", {"restaurant_id": "R001"}), ("add_to_cart", {"dish_id": "D0001"}),
         ("view_cart", {}), ("preview_order", {}), ("place_order", {"confirmation_id": "cf_xxxxxxxx"}),
         ("track_order", {"order_id": "00000000-0000-0000-0000-000000000000"}),
         ("cancel_order", {"order_id": "00000000-0000-0000-0000-000000000000"})]


@pytest.mark.parametrize("name, args", CALLS, ids=[c[0] for c in CALLS])
@pytest.mark.parametrize("extra", [{"user_id": "somebody-else"}, {"exclude_allergen": ["peanut"]}])
def test_unknown_arguments_are_rejected_not_ignored(mcp, name, args, extra):
    result = mcp.call(mcp.eval_token(), name, **args, **extra)
    assert result.is_error and "Extra inputs are not permitted" in result.text


def test_a_misspelled_safety_filter_cannot_silently_vanish(mcp, engine):
    token = mcp.eval_token()
    dish = rows(engine, "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id WHERE r.city = 'Pune' AND r.is_open "
                        "AND 'peanut' = ANY(d.allergens) LIMIT 1")[0]["id"]
    result = mcp.call(token, "add_to_cart", dish_id=dish, exclude_allergen=["peanut"])  # typo for exclude_allergens
    assert result.is_error
    assert mcp.call(token, "view_cart")["items"] == []  # and nothing was added


@pytest.mark.parametrize("name, args", [
    ("add_to_cart", {"dish_id": "x"}), ("add_to_cart", {"dish_id": "D0001", "quantity": 21}),
    ("add_to_cart", {"dish_id": "D0001", "quantity": -1}), ("add_to_cart", {"dish_id": "D0001", "mode": "append"}),
    ("add_to_cart", {"dish_id": "D0001", "quantity": 0}), ("add_to_cart", {"dish_id": "D0001", "exclude_allergens": ["sesame"]}),
    ("add_to_cart", {"dish_id": "D0001", "diet": "keto"}), ("add_to_cart", {"dish_id": "D0001", "max_total": 0}),
    ("add_to_cart", {"dish_id": "D0001", "replace_dish_id": "D0001"}),
    ("get_menu", {"restaurant_id": "R1"}), ("get_menu", {}), ("search_restaurants", {"limit": 0}),
    ("search_restaurants", {"limit": 21}), ("search_restaurants", {"min_rating": 5.5}), ("search_restaurants", {"diet": "keto"}),
    ("search_restaurants", {"exclude_allergens": ["sesame"]}), ("preview_order", {"max_total": -1}),
    ("preview_order", {"max_eta_minutes": 0}), ("place_order", {"confirmation_id": "short"}), ("place_order", {}),
    ("track_order", {"order_id": "not-a-uuid"}), ("cancel_order", {"order_id": "123"}),
])
def test_invalid_values_are_rejected(mcp, name, args):
    assert mcp.call(mcp.eval_token(), name, **args).is_error


def test_unknown_tool_is_an_error(mcp):
    assert mcp.call(mcp.eval_token(), "delete_everything").is_error


def test_a_refusal_has_a_stable_code_and_machine_readable_details(mcp, engine):
    token = mcp.eval_token(budget=100)
    dish = rows(engine, "SELECT d.id, d.price FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                        "WHERE r.city = 'Pune' AND r.is_open AND d.price > 100 ORDER BY d.id LIMIT 1")[0]
    result = mcp.call(token, "add_to_cart", dish_id=dish["id"])
    assert result.is_error and result.code == "OVER_BUDGET"
    assert result.text.splitlines()[0].startswith("Error executing tool add_to_cart: OVER_BUDGET: total ")
    assert result.details["would_be_total"] == dish["price"] and result.details["budget"] == 100
