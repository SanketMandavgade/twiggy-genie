"""Preview, place, track and cancel orders.

place_order is the one place where money is committed, so it re-checks everything:
the confirmation (owner, unused, current, unexpired), the cart (unchanged since the preview) and every
rule (diet, allergens, open, area, budget). It runs in one transaction under the user's cart lock, so two
simultaneous calls cannot both succeed.
"""
import hashlib
import hmac
import json
import secrets
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import HIGH_VALUE_THRESHOLD
from app.domain.eta import order_eta
from app.domain.hours import is_open_now
from app.domain.lifecycle import CANCELLABLE, status_at, timeline
from app.domain.rules import check_dish, effective_constraints
from app.errors import CommerceError
from app.models import Cart, Confirmation, Dish, Order, OrderItem, Restaurant, User
from app.security import MAX_TOKEN_LENGTH, hash_token
from app.services import cart as cart_service
from app.services.catalog import Context, dish_dict, distance_km


def _new_secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


async def _validate(session: AsyncSession, user: User, ctx: Context, cart: Cart, max_total, max_eta) -> dict:
    """Every rule an order must satisfy right now. Raises the first one that fails."""
    lines = await cart_service.load_lines(session, user.id)
    if not lines:
        raise CommerceError("EMPTY_CART", "your cart is empty")
    restaurant = await session.get(Restaurant, cart.restaurant_id)
    if not is_open_now(restaurant.is_open, restaurant.open_hours, ctx.now, ctx.enforce_hours):
        raise CommerceError("RESTAURANT_CLOSED", f"{restaurant.name} is closed", restaurant_id=restaurant.id)
    if restaurant.city != user.city:
        raise CommerceError("OUT_OF_DELIVERY_AREA", f"{restaurant.name} is in {restaurant.city}, you are in {user.city}")
    constraints = effective_constraints(diet=user.diet, allergens=user.allergens, cart_diet=cart.required_diet,
                                        cart_allergens=cart.extra_allergens)
    for line in lines:
        violations = check_dish(dish_dict(line.dish), constraints)
        if violations:
            raise CommerceError(violations[0].code, f"{line.dish.name}: {violations[0].message}", dish_id=line.dish.id,
                                reasons=[v.message for v in violations])
    total = sum(l.dish.price * l.quantity for l in lines)
    if total > user.budget:  # the profile budget is a hard limit, whatever else is true
        raise CommerceError("OVER_BUDGET", f"total {total} is above your budget {user.budget}", would_be_total=total,
                            budget=user.budget, profile_budget=user.budget,
                            exceeds_high_value_threshold=total > HIGH_VALUE_THRESHOLD)
    if max_total is not None and total > max_total:
        raise CommerceError("OVER_LIMIT", f"total {total} is above the limit {max_total} you set", total=total, limit=max_total)
    prep = max(l.dish.prep_minutes for l in lines)
    eta = order_eta([l.dish.prep_minutes for l in lines], distance_km(user, restaurant), ctx.speed_kmh)
    if max_eta is not None and eta > max_eta:
        raise CommerceError("ETA_LIMIT", f"delivery takes {eta} minutes, above your limit of {max_eta}", eta_minutes=eta, limit=max_eta)
    return {"lines": lines, "restaurant": restaurant, "constraints": constraints, "total": total, "prep": prep, "eta": eta}


def _snapshot_hash(user: User, cart: Cart, state: dict, max_total, max_eta) -> str:
    """A fingerprint of everything the order depends on. If any of it changes after the preview, the preview is void."""
    payload = {
        "restaurant": cart.restaurant_id,
        "items": sorted([l.dish.id, l.quantity, l.dish.price] for l in state["lines"]),
        "diet": state["constraints"].diet, "allergens": sorted(state["constraints"].allergens),
        "budget": user.budget, "address": user.address, "lat": user.lat, "lng": user.lng,
        "max_total": max_total, "max_eta": max_eta,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def preview_order(session: AsyncSession, user: User, ctx: Context, max_total: int | None = None,
                        max_eta: int | None = None) -> dict:
    cart = await cart_service.lock_cart(session, user.id)
    state = await _validate(session, user, ctx, cart, max_total, max_eta)
    # A newer preview replaces any older one (the database allows only one live confirmation per user).
    await session.execute(update(Confirmation).where(
        Confirmation.user_id == user.id, Confirmation.used_at.is_(None), Confirmation.invalidated_at.is_(None)
    ).values(invalidated_at=ctx.now))
    raw = _new_secret("cf_")
    expires_at = ctx.now + timedelta(seconds=ctx.confirmation_ttl_seconds)
    session.add(Confirmation(
        id_hash=hash_token(raw), user_id=user.id, cart_version=cart.version, total=state["total"],
        snapshot_hash=_snapshot_hash(user, cart, state, max_total, max_eta), max_total=max_total,
        max_eta_minutes=max_eta, created_at=ctx.now, expires_at=expires_at))
    await session.flush()
    return {"confirmation_id": raw, "expires_at": expires_at, "cart": await cart_service.build_view(session, user, cart, ctx),
            "total": state["total"], "eta_minutes": state["eta"], "delivery_address": user.address,
            "requires_second_confirmation": state["total"] > HIGH_VALUE_THRESHOLD}


async def place_order(session: AsyncSession, user: User, ctx: Context, confirmation_id: str,
                      second_token: str | None = None) -> dict:
    cart = await cart_service.lock_cart(session, user.id)  # serialises everything this user does to cart and orders
    confirmation = None
    if confirmation_id and len(confirmation_id) <= MAX_TOKEN_LENGTH:
        confirmation = (await session.execute(select(Confirmation).where(
            Confirmation.id_hash == hash_token(confirmation_id), Confirmation.user_id == user.id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if confirmation is None:  # unknown, mistyped, or somebody else's: indistinguishable on purpose
        raise CommerceError("NOT_FOUND", "confirmation not found", status=404)
    if confirmation.used_at is not None:
        order_id = (await session.execute(select(Order.id).where(Order.confirmation_hash == confirmation.id_hash))).scalar_one_or_none()
        raise CommerceError("CONFIRMATION_USED", "this confirmation was already used", order_id=str(order_id) if order_id else None)
    if confirmation.invalidated_at is not None:
        raise CommerceError("CONFIRMATION_SUPERSEDED", "a newer preview replaced this one; use the latest confirmation id")
    if ctx.now >= confirmation.expires_at:
        raise CommerceError("CONFIRMATION_EXPIRED", "this confirmation has expired; preview the order again",
                            expired_at=confirmation.expires_at.isoformat())
    if cart.version != confirmation.cart_version:
        raise CommerceError("CART_CHANGED", "your cart changed after the preview; preview the order again")

    state = await _validate(session, user, ctx, cart, confirmation.max_total, confirmation.max_eta_minutes)
    if (state["total"] != confirmation.total
            or _snapshot_hash(user, cart, state, confirmation.max_total, confirmation.max_eta_minutes) != confirmation.snapshot_hash):
        raise CommerceError("CART_CHANGED", "your cart or profile changed after the preview; preview the order again")

    if state["total"] > HIGH_VALUE_THRESHOLD:
        if not second_token:
            token = _new_secret("sc_")  # a new one replaces any earlier one
            confirmation.second_token_hash = hash_token(token)
            await session.flush()
            return {"status": "SECOND_CONFIRMATION_REQUIRED", "total": state["total"], "second_confirmation_token": token,
                    "expires_at": confirmation.expires_at,
                    "message": f"This order is above ₹{HIGH_VALUE_THRESHOLD}. Ask the user to confirm again, then call "
                               f"place_order with this confirmation_id and the second_confirmation_token."}
        stored = confirmation.second_token_hash
        if stored is None or len(second_token) > MAX_TOKEN_LENGTH or not hmac.compare_digest(stored, hash_token(second_token)):
            raise CommerceError("SECOND_TOKEN_INVALID", "the second confirmation token is missing, wrong or outdated")

    order = Order(user_id=user.id, restaurant_id=cart.restaurant_id, confirmation_hash=confirmation.id_hash,
                  total=state["total"], prep_minutes=state["prep"], eta_minutes=state["eta"],
                  delivery_address=user.address, placed_at=ctx.now)
    session.add(order)
    await session.flush()
    session.add_all([OrderItem(order_id=order.id, dish_id=l.dish.id, name=l.dish.name, unit_price=l.dish.price,
                               quantity=l.quantity) for l in state["lines"]])
    confirmation.used_at = ctx.now
    await cart_service.write_cart(session, cart, {}, {}, None, None, [])  # the cart's contents are now the order
    return {"status": "PLACED", "order_id": order.id, "total": order.total, "eta_minutes": order.eta_minutes,
            "placed_at": order.placed_at, "message": "Order placed."}


async def _order_view(session: AsyncSession, order: Order, ctx: Context) -> dict:
    items = (await session.execute(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id))).scalars().all()
    restaurant = await session.get(Restaurant, order.restaurant_id)
    status = status_at(order.placed_at, ctx.now, order.prep_minutes, order.eta_minutes, ctx.order_sim_speed, order.cancelled_at)
    as_of = order.cancelled_at or ctx.now  # a cancelled order's timeline stops where it was cancelled
    steps = [{"status": s["status"], "at": s["at"], "reached": as_of >= s["at"]}
             for s in timeline(order.placed_at, order.prep_minutes, order.eta_minutes, ctx.order_sim_speed)]
    return {"order_id": order.id, "status": status, "restaurant_id": order.restaurant_id, "restaurant_name": restaurant.name,
            "items": [{"dish_id": i.dish_id, "name": i.name, "quantity": i.quantity, "unit_price": i.unit_price,
                       "line_total": i.unit_price * i.quantity} for i in items],
            "total": order.total, "eta_minutes": order.eta_minutes, "delivery_address": order.delivery_address,
            "placed_at": order.placed_at, "cancelled_at": order.cancelled_at, "cancellable": status in CANCELLABLE,
            "timeline": steps}


async def _own_order(session: AsyncSession, user: User, order_id: uuid.UUID, lock: bool = False) -> Order:
    query = select(Order).where(Order.id == order_id, Order.user_id == user.id)  # someone else's order looks like no order
    order = (await session.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if order is None:
        raise CommerceError("NOT_FOUND", "order not found", status=404)
    return order


async def track_order(session: AsyncSession, user: User, ctx: Context, order_id: uuid.UUID) -> dict:
    return await _order_view(session, await _own_order(session, user, order_id), ctx)


async def list_orders(session: AsyncSession, user: User, ctx: Context, limit: int = 20) -> list[dict]:
    orders = (await session.execute(select(Order).where(Order.user_id == user.id)
                                    .order_by(Order.placed_at.desc(), Order.id).limit(limit))).scalars().all()
    return [await _order_view(session, o, ctx) for o in orders]


async def cancel_order(session: AsyncSession, user: User, ctx: Context, order_id: uuid.UUID) -> dict:
    order = await _own_order(session, user, order_id, lock=True)
    if order.cancelled_at is None:
        status = status_at(order.placed_at, ctx.now, order.prep_minutes, order.eta_minutes, ctx.order_sim_speed)
        if status not in CANCELLABLE:
            raise CommerceError("NOT_CANCELLABLE", f"an order that is {status} can no longer be cancelled; "
                                "only PLACED and ACCEPTED orders can be", status_now=status)
        order.cancelled_at = max(ctx.now, order.placed_at)
        await session.flush()
    return await _order_view(session, order, ctx)  # cancelling twice just shows the cancelled order
