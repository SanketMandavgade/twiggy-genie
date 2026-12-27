from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.deps import get_session, rate_limit
from app.schemas import EvalTokenRequest, EvalTokenResponse
from app.services import auth as service

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenResponse, dependencies=[Depends(rate_limit("eval"))])
async def create_eval_token(body: EvalTokenRequest, request: Request, session=Depends(get_session)):
    """Contract: POST {diet, allergens, city, budget} -> 200 {"token": "..."}.
    Creates a fresh user with that profile; the token works as the MCP bearer token."""
    try:
        user = await service.create_eval_user(
            session, diet=body.diet, allergens=body.allergens, city=body.city, budget=body.budget)
    except service.UnknownCity as exc:
        raise HTTPException(422, str(exc))
    ttl = timedelta(hours=request.app.state.settings.eval_token_ttl_hours)
    token, _ = await service.issue_token(session, user.id, "eval", ttl)
    await session.commit()
    return EvalTokenResponse(token=token)
