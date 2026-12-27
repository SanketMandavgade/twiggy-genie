from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import auth, cart, catalog, eval as eval_api, me, orders
from app.config import Settings, get_settings
from app.db import make_async_engine
from app.domain.clock import Clock, system_clock
from app.errors import CommerceError
from app.mcp.server import build_mcp
from app.ratelimit import RateLimiter


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or get_settings()

    holder: dict = {}  # the FastAPI app, filled in below; the MCP server reads settings, clock and database through it

    mcp_server, mcp_app = build_mcp(
        settings, get_sessionmaker=lambda: holder["app"].state.sessionmaker,
        get_state=lambda: (holder["app"].state.settings, holder["app"].state.clock))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_async_engine(settings.database_url)
        app.state.engine = engine
        app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        async with mcp_app.router.lifespan_context(mcp_app):  # starts the MCP session manager
            yield
        await engine.dispose()

    app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
    holder["app"] = app
    app.state.settings = settings
    app.state.clock = clock or system_clock  # tests inject a fixed time
    app.state.limiters = {
        "login": RateLimiter(settings.login_rate_limit),
        "signup": RateLimiter(settings.signup_rate_limit),
        "eval": RateLimiter(settings.eval_rate_limit),
    }
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(catalog.router)
    app.include_router(cart.router)
    app.include_router(orders.router)
    if settings.enable_eval_endpoint:
        app.include_router(eval_api.router)

    @app.exception_handler(CommerceError)
    async def commerce_error_handler(_: Request, exc: CommerceError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.as_body()})

    @app.get("/health", tags=["ops"])
    async def health():
        async with app.state.sessionmaker() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ok"}

    # Last, so every REST route above wins; everything else (/mcp, the OAuth metadata) is the MCP app's.
    app.mount("/", mcp_app)
    return app


app = create_app()
