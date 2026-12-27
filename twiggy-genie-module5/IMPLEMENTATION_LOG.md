# Implementation log

## 2026-12-22, Module 0: dataset inspection

Built `backend/scripts/inspect_data.py` (standard library only) and 25 tests.

Result on the official data: 0 errors, 2 warnings, 6 notes.

- Warning `README_SPICE_RANGE`: 430 dishes have `spice_level` 0; README says 1 to 5. Data kept as is.
- Warning `INJECTION_SUSPECTED`: R007, R023, R041, R058, R077, R096, R111, R118.
- Note: no restaurant is inside its `open_hours` from 02:00 to 09:59, so `is_open` is the always-on closed rule.
- Note: no availability field; 739 (restaurant, name) groups repeat; D0763/D0774 and D2284/D2286 are identical except id.
- Note: budget appears only in intent 5 and is not in the dataset README.

Tests: 25 passed. Mutation check: disabling the orphan-dish check made exactly one test fail; restored.

Not verified yet: anything about the database, API or agent (not built).

## 2026-12-22, Module 1: database and seeding

Built: settings (`app/config.py`), models, Alembic migration `0001`, idempotent seeder, docker-compose, 58 new tests.

Test run: 83 passed (PostgreSQL 16.16, Python 3.12, SQLAlchemy 2.0.59, Alembic 1.20.1, psycopg 3.3.10),
also in a clean virtualenv built only from `requirements-dev.txt`.

Problems found by the tests and fixed:
- Alembic applied the naming convention to names I had already spelled out, giving
  `ck_restaurants_ck_restaurants_open_hours_format`. Fixed with `op.f()`.
- My constraint-name test also matched Postgres's built-in domain constraints. Query narrowed to table constraints.
- A tool-environment issue, not a code bug: PostgreSQL stopped between my commands, producing "connection refused".

Mutation checks (break the code on purpose, confirm a test fails):
- Skip read-back verification: `test_readback_verification_catches_a_wrong_stored_value` failed.
- Skip the advisory lock: `test_two_seeders_at_once_both_succeed_and_agree` failed in 5 of 5 runs.
- Seeder turns spice 0 into 1: `test_every_value_is_stored_exactly_as_in_the_source` and `test_spice_level_zero_is_preserved` failed.
- Note: the read-back check compares the database with what the seeder loaded, so it cannot catch a bug in loading; the tests compare against the raw files for that reason.

Verified by hand on a fresh database: `alembic upgrade head`, `python -m scripts.seed` twice (second run 0 changes),
constraint names, D0763/D0774 both present, a `postgresql://` URL accepted.

NOT verified: `docker compose up` (no Docker in my environment); Python 3.11; Windows.

## 2026-12-22, Module 2: authentication and profiles

Built: migration `0002` (users, auth_tokens), `security.py`, `ratelimit.py`, `domain/vocab.py`, `domain/geo.py`,
`services/auth.py`, routes (signup, login, logout, me, mcp-token, eval token), `/health`, app factory.

Test run: 234 passed (151 new), also in a clean virtualenv from `requirements-dev.txt`.
Real server (uvicorn) checked with curl: health, eval token (200, `{"token": ...}`), signup, `/api/me`, 401 without a token.

Problems found and fixed:
- A test expected `ck_users_kind_valid` for `kind='admin'`, but that row breaks two constraints and Postgres reports
  the alphabetically first. Test corrected; the row is rejected either way.
- The dev database was empty after my earlier `alembic downgrade base` check; the new "database not seeded" city error message
  made that obvious. Not a code bug.
- My shell command killed itself with `pkill -f` (the pattern matched its own command line). Tooling, not code.

Mutation checks (broke the code, confirmed a test fails): ignoring expiry, ignoring revocation, ignoring token kind,
storing the raw token (also blocked by the `token_hash_format` CHECK), accepting unknown PATCH fields,
accepting any password for a known email.

Decisions to remember:
- Eval endpoint returns 200 (not 201), body exactly `{"token": ...}`, ignores extra request fields.
- Unknown allergens are rejected (422), not dropped. Risk: a client sending a word outside the dataset's seven
  allergens gets 422. "nuts" expands to peanut and tree_nut (the safe direction).
- Eval tokens are rejected by the REST API on purpose (audience separation).

NOT verified: login timing equality (the dummy-hash design is in place but no timing test exists); multiple server
processes (rate limits are per process); Python 3.11; Windows; `docker compose up`.

## 2026-12-24, Module 3: commerce rules, search, menus, cart

Built: `domain/rules.py` (diet and allergen rules, fail closed), `eta.py`, `hours.py`, `clock.py`; `services/catalog.py`, `services/cart.py`;
routes under `/api/restaurants` and `/api/cart`; migration `0003` (carts, cart_items); `CommerceError` with stable codes.

Test run: 494 passed (260 new), 80 s, in a clean virtualenv built from `requirements-dev.txt`.
Real server checked with curl: jain + peanut-free search (9 restaurants), add 2 (572 of 600), 22 portions refused, ordinary vegetarian dish refused to a Jain user.

Test-side problems found and fixed (none were application bugs):
- A helper's `:city IS NULL` query parameter had no type, so PostgreSQL refused it (AmbiguousParameter). Added casts.
- A test assumed a restaurant's ETA equals the fastest of the 5 dishes shown; it is the fastest of all matching dishes. Test changed.
- A test needed a restaurant mixing soy and non-soy dishes in Pune; none exists (every Chinese-restaurant dish contains soy, as found in Module 0). Switched to dairy.

Mutation checks, 23 in total, all caught: Jain flag no longer required; veg allowing egg; allergen check removed; unknown veg_type not failing closed;
missing allergen data not failing closed; a request loosening the diet; hours end inclusive; ETA rounding instead of ceiling; budget off by one;
budget check removed; `max_total` raising the budget; new cart judged against the old total; decreases needing the budget check; closed restaurants accepted;
other-city dishes accepted; cart row lock removed (lost updates detected); tightening not checked against existing lines; restrictions not remembered;
safety skipped on increases; cart lines loaded for all users; search and menus showing unsafe dishes; search leaving the user's city.

Design points decided while building:
- `add_to_cart`'s `quantity` is optional: default 1, or the replaced line's quantity in a swap (so "swap paneer for something less spicy" keeps the amount).
- Setting quantity 0 for a dish not in the cart is a harmless no-op, so an agent's repeated removal cannot fail.
- A new cart (`replace_cart`) is budget-checked on its own total, not against the old cart's total (a mutation test found the gap).
- Search shows restaurants with at least one safe matching dish; closed ones are hidden unless `include_closed`.
- `veg=true` means vegetarian dishes only; there is no "non-veg only" filter.

Not verified: more than one server process; `ENFORCE_OPEN_HOURS` against the real clock (tests use an injected clock); Windows; `docker compose up`; Python 3.11.
Not built yet (Module 4): preview, confirmation ids, place_order, order lifecycle.

## 2026-12-25, Module 4: confirmation, ordering, lifecycle, cancellation

Built: migration `0004` (confirmations, orders, order_items), `services/orders.py`, `domain/lifecycle.py`, `schemas_orders.py`,
`api/orders.py` (preview, place, list, track, cancel), settings `CONFIRMATION_TTL_SECONDS` and `ORDER_SIM_SPEED`.

Test run: 692 passed (198 new), about 2 minutes, in a clean virtualenv built from `requirements-dev.txt`.
Real server checked with curl on the real clock: a 2,143 order needed both stages; a wrong token was refused; replay refused;
track showed the five-step timeline; cancel worked and was idempotent.

Application bugs found and fixed while testing:
- A restriction sent with a no-op quantity change (set the same quantity, add `exclude_allergens`) was silently ignored: not stored and
  not checked against the cart. It is now applied and remembered whenever supplied (found by a Module 4 test; Module 3 tests had missed it).
- The same instant was printed as `+05:30` or `Z` depending on whether it came from memory or the database. All order timestamps are now IST.

Test-side problems (not application bugs): a 2,001 cart whose first line already had quantity 1, so "changing" it to 1 changed nothing;
no 2-dish combination of veg allergen-free dishes totals exactly 2,000 or 1,999 (the helper now uses any dish with a nonveg, no-allergen user).

Mutation checks, 31 in total plus 3 lock experiments, all caught: owner not checked on confirmations; replay accepted; superseded accepted;
expiry off by one and absent; cart version not compared; fingerprint not compared; confirmation never marked used; cart not emptied; older
previews not invalidated; budget unchecked; max_total and max_eta unchecked; closed restaurant and allergens not re-checked at placing;
threshold `>=` instead of `>`; second stage skipped; any token accepted; preview not flagging high value; cancel allowed while PREPARING;
ACCEPTED at 2 minutes; cancel skipping the status check; cancelled order showing a lifecycle status; repeat cancel not idempotent;
orders and the order list not scoped to the user; early commit breaking atomicity; cart lock removed.
Lock experiment: removing only the confirmation lock changes nothing; removing only the cart lock breaks place-versus-add; removing both lets
simultaneous placements through (the unique constraint on `orders.confirmation_hash` would still refuse the second order).

Decisions made while building:
- Cancellation window and lifecycle offsets (1, 3 minutes, prep time, ETA) are my assumptions; the challenge fixes only the five statuses.
- The first `place_order` call for an order above 2,000 returns 200 `SECOND_CONFIRMATION_REQUIRED` (not an error) and does not spend the confirmation.
- A second token supplied for an order of 2,000 or less is ignored.
- `place_order` reports a stale cart before it reports a rule violation, except that rule violations are reported before profile-only changes.

Not verified: more than one server process; hosting; Python 3.11; Windows; `docker compose up`. Not built yet: the MCP server (Module 5) and Genie.

## 2026-12-25, Module 5: MCP server

Built: `app/mcp/server.py` (8 tools, token verifier, strict arguments, Host/Origin allow-list), mounted at `/mcp` in `main.py`;
shared pieces extracted so MCP reuses them: `tighten_request` (domain/vocab), `make_context` (services/catalog), `committing` (db).
SDK: `mcp` 2.4.1 (`MCPServer`, Streamable HTTP, `TokenVerifier`, `get_access_token`).

Test run: 809 passed (117 new: 64 protocol, authentication and schema, 39 ordering and safeguards, 14 isolation and concurrency),
about 3 minutes, in a brand-new virtualenv built only from the pinned requirements.
Real clients: the official Python SDK client against a real uvicorn server on a free port (in the tests), and the MCP Inspector CLI 0.21 (Node)
by hand: tools/list (8 tools, all with outputSchema), search for a Jain peanut-free user, add_to_cart, refused quantity 25 and refused `user_id`, preview, place (PLACED).
Raw JSON-RPC with curl: 401 without or with a bad token, 8 tools with a valid one.

Found by running a real client, not by reading docs:
- The SDK silently ignores unknown tool arguments. A misspelled `exclude_allergen` or an injected `user_id` was accepted without error. Every tool now
  refuses unknown arguments and says so in its schema (`additionalProperties: false`). A test sends both through a real client.
- The SDK prefixes tool errors with `Error executing tool <name>: `; the code is still there and parseable, documented in the README.
- The SDK's default host protection allows only localhost; deployed hosts would all fail with 421. `PUBLIC_BASE_URL` is now always an allowed host.
- The shared test server was throttled by my own eval-token rate limit (more than 120 test users per minute from one IP). Limits are raised for that test server only.

Test-side problems (not application bugs): a parser expecting the code at the start of the text; a substring assertion matching "profile" in a description;
two dishes from different restaurants, so a cart refusal was DIFFERENT_RESTAURANT rather than the diet rule (this one also showed a mutation "caught"
for the wrong reason, so I re-ran it after fixing the test: the check is to confirm the baseline passes before trusting a catch).

Mutation checks (18, all caught in the end): web tokens accepted; wrong user for the caller; unknown arguments ignored; refusals losing their code;
place_order dropping the second token; add_to_cart dropping exclude_allergens, max_total or the diet tightening; search and get_menu ignoring restrictions;
Host/Origin protection off; stateful sessions; cancel_order not cancelling; a renamed tool; injected clock ignored; changes never committed;
token expiry and revocation ignored. Two survived first (the diet tightening on add_to_cart and the get_menu restrictions): real test gaps, now covered.

Not verified: Claude Desktop, Cursor and claude.ai (OAuth-only clients cannot connect); deployment and a public Host; several server processes; Python 3.11; Windows;
`docker compose up`.
