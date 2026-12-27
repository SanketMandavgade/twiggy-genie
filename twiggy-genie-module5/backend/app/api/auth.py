from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.deps import current_web_user, get_session, rate_limit
from app.schemas import LoginRequest, SignupRequest, TokenOut, UserOut
from app.security import hash_password
from app.services import auth as service

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _web_ttl(request: Request) -> timedelta:
    return timedelta(days=request.app.state.settings.web_token_ttl_days)


@router.post("/signup", response_model=TokenOut, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit("signup"))])
async def signup(body: SignupRequest, request: Request, session=Depends(get_session)):
    password_hash = await hash_password(body.password)
    try:
        user = await service.create_regular_user(
            session, email=body.email, password_hash=password_hash, diet=body.diet, allergens=body.allergens,
            city=body.city, budget=body.budget, address=body.address)
    except service.EmailTaken:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    except service.UnknownCity as exc:
        raise HTTPException(422, str(exc))
    token, expires_at = await service.issue_token(session, user.id, "web", _web_ttl(request))
    await session.commit()
    return TokenOut(token=token, expires_at=expires_at, user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenOut, dependencies=[Depends(rate_limit("login"))])
async def login(body: LoginRequest, request: Request, session=Depends(get_session)):
    user = await service.check_credentials(session, body.email, body.password)
    if user is None:  # same answer for unknown email and wrong password
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    token, expires_at = await service.issue_token(session, user.id, "web", _web_ttl(request))
    await session.commit()
    return TokenOut(token=token, expires_at=expires_at, user=UserOut.model_validate(user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(context=Depends(current_web_user), session=Depends(get_session)):
    await service.revoke_token(session, context.token_hash)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
