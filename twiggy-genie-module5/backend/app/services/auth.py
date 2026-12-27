"""Accounts, tokens and profiles. No HTTP in here: routes call these functions.

Functions add and flush; the route commits once, so signup and its first token are atomic.
"""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.geo import haversine_km
from app.models import AuthToken, Restaurant, User
from app.security import MAX_TOKEN_LENGTH, hash_token, new_token, verify_password

MAX_ADDRESS_DISTANCE_KM = 50  # a user-supplied location must be in (or near) their city


class EmailTaken(Exception):
    pass


class UnknownCity(ValueError):
    pass


class ProfileError(ValueError):
    pass


@dataclass
class AuthContext:
    user: User
    token_hash: str
    token_kind: str


def simulated_address(city: str, eval_user: bool = False) -> str:
    # The dataset has no street addresses. This label says plainly that the location is invented.
    who = " (eval user)" if eval_user else ""
    return f"Simulated address{who}: city centre, {city}"


async def resolve_city(session: AsyncSession, name: str) -> tuple[str, float, float]:
    """Canonical city name and its centre: the mean position of that city's restaurants."""
    row = (await session.execute(
        select(Restaurant.city, func.avg(Restaurant.lat), func.avg(Restaurant.lng))
        .where(func.lower(Restaurant.city) == name.strip().lower())
        .group_by(Restaurant.city))).first()
    if row is None:
        cities = (await session.execute(select(Restaurant.city).distinct().order_by(Restaurant.city))).scalars().all()
        raise UnknownCity(f"unknown city {name!r}; available: {', '.join(cities) or 'none (database not seeded)'}")
    return row[0], float(row[1]), float(row[2])


async def _add_user(session: AsyncSession, user: User) -> User:
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        if getattr(exc.orig.diag, "constraint_name", None) == "uq_users_email":
            raise EmailTaken from exc
        raise
    return user


async def create_regular_user(session: AsyncSession, *, email: str, password_hash: str, diet: str,
                              allergens: list[str], city: str, budget: int, address: str | None) -> User:
    canonical, lat, lng = await resolve_city(session, city)
    return await _add_user(session, User(
        kind="regular", email=email.strip().lower(), password_hash=password_hash, diet=diet,
        allergens=allergens, budget=budget, city=canonical, address=address or simulated_address(canonical),
        lat=lat, lng=lng, location_source="city_centre"))


async def create_eval_user(session: AsyncSession, *, diet: str, allergens: list[str], city: str, budget: int) -> User:
    canonical, lat, lng = await resolve_city(session, city)
    return await _add_user(session, User(
        kind="eval", email=None, password_hash=None, diet=diet, allergens=allergens, budget=budget,
        city=canonical, address=simulated_address(canonical, eval_user=True), lat=lat, lng=lng,
        location_source="city_centre"))


async def issue_token(session: AsyncSession, user_id, kind: str, ttl: timedelta) -> tuple[str, datetime]:
    raw = new_token()
    expires_at = datetime.now(UTC) + ttl
    session.add(AuthToken(token_hash=hash_token(raw), user_id=user_id, kind=kind, expires_at=expires_at))
    await session.flush()
    return raw, expires_at  # the raw token exists only here and in the response; the database keeps its hash


async def authenticate(session: AsyncSession, raw_token: str | None, kinds: set[str]) -> AuthContext | None:
    """The user behind a token, or None if it is unknown, the wrong kind, expired or revoked.
    The caller cannot tell which, so the answer leaks nothing."""
    if not raw_token or len(raw_token) > MAX_TOKEN_LENGTH:
        return None
    token_hash = hash_token(raw_token)
    row = (await session.execute(
        select(User, AuthToken.kind)
        .join(AuthToken, AuthToken.user_id == User.id)
        .where(AuthToken.token_hash == token_hash, AuthToken.kind.in_(kinds),
               AuthToken.revoked_at.is_(None), AuthToken.expires_at > func.now()))).first()
    return AuthContext(row[0], token_hash, row[1]) if row else None


async def revoke_token(session: AsyncSession, token_hash: str) -> None:
    await session.execute(update(AuthToken).where(
        AuthToken.token_hash == token_hash, AuthToken.revoked_at.is_(None)).values(revoked_at=func.now()))


async def check_credentials(session: AsyncSession, email: str, password: str) -> User | None:
    user = (await session.execute(select(User).where(User.email == email.strip().lower()))).scalar_one_or_none()
    # Always run a verification, even for an unknown email, so timing does not reveal which emails exist.
    ok = await verify_password(user.password_hash if user else None, password)
    return user if ok and user else None


async def update_profile(session: AsyncSession, user: User, changes: dict) -> User:
    """Apply a partial update to this user only. `changes` holds just the fields the client sent."""
    changes = dict(changes)
    coordinates = {k: changes.pop(k) for k in ("lat", "lng") if k in changes}
    if coordinates and set(coordinates) != {"lat", "lng"}:
        raise ProfileError("lat and lng must be given together")

    if "city" in changes:
        city, clat, clng = await resolve_city(session, changes["city"])  # may raise UnknownCity
    else:
        city, clat, clng = await resolve_city(session, user.city)
    city_changed = city != user.city

    for field in ("diet", "allergens", "budget"):
        if field in changes:
            setattr(user, field, changes[field])
    if "address" in changes:
        user.address = changes["address"]

    if coordinates:
        if haversine_km(coordinates["lat"], coordinates["lng"], clat, clng) > MAX_ADDRESS_DISTANCE_KM:
            raise ProfileError(f"location must be within {MAX_ADDRESS_DISTANCE_KM} km of the centre of {city}")
        user.lat, user.lng, user.location_source = coordinates["lat"], coordinates["lng"], "user"
    elif city_changed:
        # Old coordinates belong to the old city, so fall back to the new city's centre.
        user.lat, user.lng, user.location_source = clat, clng, "city_centre"
        if "address" not in changes:
            user.address = simulated_address(city)
    user.city = city
    await session.flush()
    return user
