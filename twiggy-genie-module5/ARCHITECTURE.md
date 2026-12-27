# Architecture

Modular monolith: one FastAPI service (REST, MCP, agent) on PostgreSQL. The full design lives in the
project architecture document; this file records what is actually built, section by section.

## Data layer (Module 0)

- The official files in `data/` are the single source of truth and are never edited. A test pins their SHA-256.
- `inspect_data.py` validates schema, ids, relationships, JSON/CSV agreement, enums, ranges, diet and
  allergen coherence, opening hours, duplicates, injection-like text and the sample intents.
- Errors fail the run. Known oddities are warnings that a test pins, so a new surprise fails the build.

### Decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| Exact type checks (`type(v) is int`) | `True` is an `int` in Python; a boolean in a numeric field must be rejected | Stricter than needed for harmless data |
| Allergen vocabulary pinned in code | Safety rules depend on it; a new value must be a conscious decision | Must be edited if the dataset changes |
| Injected text is flagged by record id, never quoted | A report must not become a new channel for the injection | Reviewer must open the source file |
| Report has no timestamp | Same input gives the same file; diffs show real change | No "generated at" line |

## Database layer (Module 1)

Tables `restaurants` and `dishes` (migration `0001`). Later modules add users, carts, orders by new migrations.

### Decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| PostgreSQL only, also in tests | CHECK regexes, arrays, locks and constraint names are Postgres behaviour; SQLite would hide bugs | Tests need a running database |
| Dataset ids are the primary keys, as text | The challenge and hidden tests use `R001`/`D0001` | Text keys are slightly larger than integers |
| Allergens as a Postgres `text[]` with a CHECK and a GIN index | The safety filter becomes one query (`NOT allergens && ARRAY[...]`) and no join table | Less portable than a join table |
| CHECK constraints instead of Postgres ENUM types | Adding a value later is a simple migration; ENUMs are awkward to alter | Vocabulary is repeated in the model and migration |
| Migrations written by hand, names wrapped in `op.f()` | Every constraint is a visible decision; Alembic otherwise applies the naming convention twice (a real bug the tests caught) | More typing than autogenerate |
| `UNIQUE (id, restaurant_id)` on dishes | Later cart lines can reference both columns, so a line cannot pair a dish with the wrong restaurant | One extra index |
| Floats stored as `double precision` | A Python float round-trips exactly, so values equal the source | Not for money (prices are integers) |
| One driver, psycopg 3 | Sync for Alembic and scripts, async for the app later | None noted |

### Seeder guarantees

Validated first (Module 0 inspector), one transaction, idempotent, every row read back and compared
with the source before commit, extra rows reported but never deleted, and a Postgres advisory lock so
two simultaneous seeders take turns.

## Authentication layer (Module 2)

FastAPI with async SQLAlchemy (psycopg 3). Routes are thin; `services/auth.py` holds the logic; `security.py` the hashing.

| Decision | Why | Trade-off |
|---|---|---|
| Opaque random tokens, SHA-256 stored | Revocable, no secret to leak from the database; tokens carry 256 random bits, so a fast hash is safe | One database lookup per request |
| Argon2id for passwords, run in a thread | Passwords are guessable, so hashing must be slow and memory-hard; a thread keeps the event loop free | About 50 ms of CPU per login |
| Token kinds with separate audiences | A leaked MCP or eval token cannot drive the account API; `authenticate()` takes the allowed kinds | Eval tokens cannot call REST routes |
| Same 401 for unknown, wrong-kind, expired and revoked tokens | The caller learns nothing about why | Harder debugging; the log has detail |
| Same 401 and a dummy hash check for unknown emails | Stops email probing by message or timing | Signup still reveals a taken email (409) |
| `extra="forbid"` on every request model except the eval endpoint | Mass assignment (`kind`, `id`, `email`) fails loudly; eval ignores extras because it is the organisers' contract | Eval is more permissive by design |
| Database CHECKs mirror the rules | A regular user must have credentials, an eval user must not; emails are lower-case; token hashes are 64 hex characters | Rules exist in two places |
| In-memory rate limits | Protects login, signup and the open eval endpoint with no extra service | Per process; several instances would each count separately |
| City centre = mean of the city's restaurant coordinates, labelled simulated | Delivery distance needs coordinates; the dataset has none for users | An approximation, and says so |
| Bearer tokens only; no cookie yet | Smallest attack surface for now | The web UI (Module 9) will add an HttpOnly cookie and an Origin check |

Eval users: `kind = eval`, no email, no password, a 24-hour `eval` token. The endpoint can be disabled with `ENABLE_EVAL_ENDPOINT`.

## Commerce layer (Module 3)

`domain/rules.py` is the only place that decides whether a dish is allowed: `check_dish(dish, constraints)`.
Search, menus and the cart all call it, so the rules cannot drift apart. Later modules (preview, place_order, MCP) call the same function.

| Decision | Why | Trade-off |
|---|---|---|
| Fail closed on unreadable dish data | A safety check that cannot read the data must not say "fine" | A data fault hides dishes instead of showing them |
| Strictness order jain > veg > eggetarian > nonveg; requests only tighten | A caller (or a model) can never widen what a user may eat | Loosening requires editing the profile |
| Safety checked in Python, not in SQL | One implementation, easy to test against an independent oracle (all 3,000 dishes) | Search loads a city's dishes (at most about 500 rows) |
| Unsafe dishes are hidden, not marked | The user (or model) never sees an option it must not take; `hidden_count` says some are hidden | Less transparency about why |
| Cart safety checks run on additions and increases, all lines revalidated | Tightened rules must hold for what is already there; removal must always work | A cart made invalid by a profile change blocks adding until the bad line is removed |
| Cart row locked (`SELECT ... FOR UPDATE`) for every change | No lost updates, no two requests jointly breaking the budget | Same-user requests queue |
| Database enforces one restaurant per cart (composite foreign keys) and quantity 1 to 20 | Even a bug in the service cannot store an inconsistent cart | Constraints repeat service rules |
| `version` on the cart, bumped only on real changes | Order confirmations (Module 4) bind to it, so a changed cart invalidates a preview | None |
| Opening hours behind `ENFORCE_OPEN_HOURS` (default off), `is_open` always on | No restaurant is inside its hours from 02:00 to 09:59 IST; enforcing would fail every order then | Hours are not checked on the live server unless switched on |
| Injected clock (`app.state.clock`) | Hours and boundaries are testable without sleeping | One more parameter |
| Restaurant descriptions are never selected into any response | 8 contain prompt injection; the safest text is text that never leaves the server | Free-text search ignores descriptions |
| Refusals are `CommerceError(code, message, details)` | The MCP tools (Module 5) reuse the same codes | None |

## Orders layer (Module 4)

Order flow: `preview_order` (validate, store a confirmation) then `place_order` (re-validate, create the order), with a second token above ₹2,000.

```
preview:  lock cart -> validate every rule -> invalidate older previews -> store {hash(id), user, cart version,
          fingerprint, total, limits, expiry} -> return id
place:    lock cart -> load confirmation (this user only, row locked) -> used? replaced? expired? cart version changed?
          -> re-validate every rule -> fingerprint equal? -> total > 2000 ? (first call: issue token, stop;
          second call: check token) -> insert order + items, mark confirmation used, empty cart -> commit
```

| Decision | Why | Trade-off |
|---|---|---|
| The confirmation id lives in the database and is checked in code | A model (or any client) cannot place an order by claiming consent; the server decides what is valid | A client must call preview first |
| Bound to user, cart version and a fingerprint of order, profile and limits | The preview shows exactly what will be ordered; changing the cart or profile voids it | Changing the address voids a preview too |
| Version check and fingerprint check both exist | The version catches any cart edit cheaply; the fingerprint also catches profile and limit changes | Overlapping checks |
| Single use, one live confirmation per user (partial unique index) | Replay and stale previews are impossible by construction | A second preview kills the first |
| Second confirmation is a token issued by the first `place_order` call, bound to the confirmation | The order id still comes only from `preview_order`; a client cannot pre-set a flag, it must make a second round trip | The token proves a second call, not a second human; Genie shows the second prompt itself |
| Profile budget re-checked at preview and place, independent of the token | A valid token never raises the budget | None |
| Status is computed, not stored | Deterministic, testable with a fake clock, no worker process | History of status changes is not stored |
| Cancel only in the first 3 minutes (PLACED, ACCEPTED) | Once cooking starts it cannot be undone; the challenge gives no rule | Window is an assumption |
| App clock (injectable) for placing, expiry and status; every timestamp is output in IST | Time-dependent behaviour is testable without sleeping and output is consistent | The clock must be right on the server |
| Foreign order, confirmation or token answers 404 | An outsider cannot tell whether an id exists | Less helpful error for a typo |
| Unique `orders.confirmation_hash` | A last line of defence against double placement if the locks were ever wrong | None |
| Order items copy name and price | History does not change when menu prices do | Duplicated data |

Locks: the cart row lock serialises everything one user does (add, preview, place), which also protects "place while the cart changes".
The confirmation row lock independently serialises two placements of the same confirmation. Either alone prevents a double order;
tests show that removing both lets the race through.

## MCP layer (Module 5)

`app/mcp/server.py` is thin: it authenticates, opens a session, calls the same service function the REST route calls, and maps a refusal to a tool error.
There is no business rule in it. The FastAPI app mounts the MCP app last, at `/`, so REST routes win and `/mcp` is answered without a redirect.

```
client --Bearer--> /mcp --> RequireAuth (TwiggyTokenVerifier: hash lookup, kind in {mcp, eval}, expiry, revocation)
        --> tool (arguments validated, unknown ones refused) --> run(): user from the token, new DB session, services.*, commit
        --> structured result (outputSchema) or ToolError "CODE: message" + JSON details
```

| Decision | Why | Trade-off |
|---|---|---|
| MCP tools call the existing services, not REST | One implementation of every rule; REST and MCP cannot drift | Tool code must map arguments carefully (tests prove it forwards every safety argument) |
| Token verified by `authenticate()` (shared with REST), kinds {mcp, eval} | Same hashing, expiry and revocation; web tokens cannot be used here | Eval tokens cannot call REST |
| User identity only from the token (`client_id` of the verified token), no user argument anywhere | Isolation cannot be bypassed by an argument or by injected text | None |
| Every tool rejects unknown arguments (patched in after registration) | The SDK ignores them by default, so a misspelled `exclude_allergens` would silently vanish; found by a real-client probe | Uses SDK internals (`_tool_manager`); a test through a real client guards it |
| Stateless HTTP and JSON responses | Every request is authenticated alone; nothing lives in server memory; works behind any proxy | No server-initiated messages |
| Explicit Host/Origin allow-list (public URL host always allowed) | The SDK's default only allows localhost and would reject every deployed request | One more setting to get right (`PUBLIC_BASE_URL`) |
| Bearer token, not OAuth | The challenge's test-token contract is a bearer token | OAuth-only clients cannot connect; the 401 advertises protected-resource metadata pointing at an issuer we do not run |
| Typed outputs reuse the REST response models | One schema per concept | REST field names appear in MCP |
| Refusals are MCP tool errors with a code and JSON details | Clients see `isError`; programs get the code | The SDK prefixes the text with `Error executing tool <name>:` |

Tested with real clients over real HTTP (a uvicorn server on a free port): the official Python SDK client in `tests/mcp`, and the MCP Inspector CLI by hand.
