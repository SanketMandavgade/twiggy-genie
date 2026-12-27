"""Real MCP testing: a real uvicorn server on a real port, and the official MCP Python client talking to it over HTTP.
Nothing here calls tool functions directly."""
import asyncio
import json
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx
import httpx2
import pytest
import sqlalchemy as sa
import uvicorn
from mcp import Client

from app.config import Settings
from app.domain.clock import system_clock
from app.main import create_app
from scripts.seed import seed


class FakeClock:
    """Real time unless a test pins it (for expiry and cancellation windows)."""
    def __init__(self):
        self.override = None

    def __call__(self):
        return self.override or system_clock()

    def set(self, moment):
        self.override = moment


class Bearer(httpx2.Auth):
    def __init__(self, token):
        self.token = token

    def auth_flow(self, request):
        if self.token:
            request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


@dataclass
class Result:
    is_error: bool
    text: str
    data: dict | None
    code: str | None = None
    details: dict = field(default_factory=dict)

    def __getitem__(self, key):
        return self.data[key]


def _parse(result) -> Result:
    text = "\n".join(getattr(c, "text", "") for c in result.content)
    code, details = None, {}
    if result.is_error:
        # The SDK adds "Error executing tool <name>: " in front of our "CODE: message" line.
        match = re.match(r"^(?:Error executing tool \w+: )?([A-Z_]+): ", text)
        if match:
            code = match.group(1)
            lines = text.splitlines()
            if len(lines) > 1:
                details = json.loads(lines[1])
    return Result(bool(result.is_error), text, result.structured_content, code, details)


class McpHandle:
    """What the tests use: call tools as a given user, and see the server's URLs."""
    def __init__(self, base_url: str, clock: FakeClock):
        self.base_url, self.url, self.clock = base_url, base_url + "/mcp", clock

    def eval_token(self, diet="nonveg", allergens=(), city="Pune", budget=5000) -> str:
        response = httpx.post(self.base_url + "/api/eval/token",
                              json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        assert response.status_code == 200, response.text
        return response.json()["token"]

    def web_user(self, email, **profile):
        body = {"email": email, "password": "correct horse battery", "diet": "nonveg", "allergens": [], "city": "Pune",
                "budget": 5000, **profile}
        response = httpx.post(self.base_url + "/api/auth/signup", json=body)
        assert response.status_code == 201, response.text
        return response.json()["token"]

    def mcp_token_for(self, web_token) -> str:
        response = httpx.post(self.base_url + "/api/me/mcp-token", headers={"Authorization": f"Bearer {web_token}"})
        assert response.status_code == 201, response.text
        return response.json()["token"]

    async def _one(self, token, name, arguments):
        async with Client(self.url, auth=Bearer(token)) as client:
            return _parse(await client.call_tool(name, arguments))

    def call(self, token, name, **arguments) -> Result:
        return asyncio.run(self._one(token, name, arguments))

    def call_many(self, jobs) -> list[Result]:
        """Several tool calls at the same moment, each over its own connection."""
        async def main():
            return await asyncio.gather(*(self._one(t, n, a) for t, n, a in jobs))
        return asyncio.run(main())

    def tools(self, token):
        async def main():
            async with Client(self.url, auth=Bearer(token)) as client:
                return (await client.list_tools()).tools
        return asyncio.run(main())

    def session(self, token, scenario):
        """Run `async scenario(client)` inside ONE MCP session."""
        async def main():
            async with Client(self.url, auth=Bearer(token)) as client:
                return await scenario(client)
        return asyncio.run(main())

    def post(self, body, token=None, **headers):
        """A raw JSON-RPC POST, for protocol-level checks."""
        base = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
        if token:
            base["authorization"] = f"Bearer {token}"
        return httpx.post(self.url, json=body, headers={**base, **headers})


@contextmanager
def running_server(test_url: str, clock: FakeClock, **settings):
    """Start the real app under uvicorn on a free port; yield its base URL."""
    app = create_app(Settings(_env_file=None, database_url=test_url, **settings), clock=clock)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        assert thread.is_alive() and time.time() < deadline, "server did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=20)


@pytest.fixture(scope="session")
def _server(engine, test_url):
    clock = FakeClock()
    # The rate limits are tested on their own (tests/api); the shared server must not throttle hundreds of test users.
    with running_server(test_url, clock, eval_rate_limit=100_000, signup_rate_limit=100_000, login_rate_limit=100_000) as base_url:
        yield base_url, clock


@pytest.fixture
def mcp(_server, engine):
    """The shared real server, with the catalog seeded, no users, and the real clock."""
    base_url, clock = _server
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE auth_tokens, users CASCADE"))
        seeded = conn.execute(sa.text("SELECT count(*) FROM restaurants")).scalar() == 120
    if not seeded:
        seed(engine)
    clock.set(None)
    yield McpHandle(base_url, clock)
    clock.set(None)
