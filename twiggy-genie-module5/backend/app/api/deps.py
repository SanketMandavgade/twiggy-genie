from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db import committing  # noqa: F401  (re-exported for the routes)
from app.services.auth import AuthContext, authenticate
from app.services.catalog import Context, make_context

bearer_scheme = HTTPBearer(auto_error=False, description="Token from signup, login, or /api/eval/token")


async def get_session(request: Request):
    async with request.app.state.sessionmaker() as session:
        yield session


def unauthorized() -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing token", headers={"WWW-Authenticate": "Bearer"})


def require_token(kinds: set[str]):
    """Dependency factory: who is calling, if they hold a valid token of one of these kinds."""
    async def dependency(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
                         session=Depends(get_session)) -> AuthContext:
        if credentials is None:
            raise unauthorized()
        context = await authenticate(session, credentials.credentials, kinds)
        if context is None:
            raise unauthorized()
        return context
    return dependency


# Tokens have an audience. 'web' tokens drive this REST API; 'mcp' and 'eval' tokens are for the MCP server only.
current_web_user = require_token({"web"})


def rate_limit(name: str):
    async def dependency(request: Request) -> None:
        limiter = request.app.state.limiters[name]
        if not limiter.allow(request.client.host if request.client else "unknown"):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests, slow down",
                                headers={"Retry-After": "60"})
    return dependency


def commerce_context(request: Request) -> Context:
    return make_context(request.app.state.settings, request.app.state.clock)
