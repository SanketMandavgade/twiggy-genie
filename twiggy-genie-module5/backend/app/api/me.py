from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.deps import current_web_user, get_session
from app.schemas import McpTokenOut, ProfileUpdate, UserOut
from app.services import auth as service

# There is no user id anywhere in these routes: the caller is whoever the token says.
router = APIRouter(prefix="/api/me", tags=["profile"])


@router.get("", response_model=UserOut)
async def get_profile(context=Depends(current_web_user)):
    return context.user


@router.patch("", response_model=UserOut)
async def update_profile(body: ProfileUpdate, context=Depends(current_web_user), session=Depends(get_session)):
    changes = body.model_dump(include=body.model_fields_set)  # only what the client actually sent
    try:
        user = await service.update_profile(session, context.user, changes)
    except (service.UnknownCity, service.ProfileError) as exc:
        await session.rollback()
        raise HTTPException(422, str(exc))
    await session.commit()
    return user


@router.post("/mcp-token", response_model=McpTokenOut, status_code=status.HTTP_201_CREATED)
async def create_mcp_token(request: Request, context=Depends(current_web_user), session=Depends(get_session)):
    """A token an MCP client (Inspector, Cursor, ...) can use as its bearer token."""
    ttl = timedelta(days=request.app.state.settings.mcp_token_ttl_days)
    token, expires_at = await service.issue_token(session, context.user.id, "mcp", ttl)
    await session.commit()
    return McpTokenOut(token=token, expires_at=expires_at)
