"""The cart. Every change runs in one transaction that first locks the user's cart row, so two
requests for the same user take turns (no lost updates, no budget race). Nothing here takes a
user id from the caller: the user always comes from the authenticated token."""
from dataclasses import dataclass

from sqlalchemy import and_, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import HIGH_VALUE_THRESHOLD, MAX_LINE_QUANTITY
from app.domain.eta import order_eta
from app.domain.hours import is_open_now
from app.domain.rules import check_dish, effective_constraints, stricter_diet
from app.errors import CommerceError
from app.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas_commerce import AddToCartRequest
from app.services.catalog import Context, dish_dict, distance_km


@dataclass
class Line:
    dish: Dish
    quantity: int


async def lock_cart(session: AsyncSession, user_id) -> Cart:
    await session.execute(pg_insert(Cart).values(user_id=user_id).on_conflict_do_nothing(index_elements=["user_id"]))
    return (await session.execute(select(Cart).where(Cart.user_id == user_id).with_for_update()
                                  .execution_options(populate_existing=True))).scalar_one()


async def load_lines(session: AsyncSession, user_id) -> list[Line]:
    rows = (await session.execute(
        select(CartItem.quantity, Dish).join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.user_id == user_id).order_by(Dish.id))).all()
    return [Line(dish, quantity) for quantity, dish in rows]


def _total(quantities: dict[str, int], dishes: dict[str, Dish]) -> int:
    return sum(dishes[d].price * q for d, q in quantities.items())


async def build_view(session: AsyncSession, user: User, cart: Cart, ctx: Context) -> dict:
    """The cart as the user sees it, plus `issues`: reasons it could not be ordered right now."""
    lines = await load_lines(session, user.id)
    restaurant = await session.get(Restaurant, cart.restaurant_id) if lines else None
    constraints = effective_constraints(diet=user.diet, allergens=user.allergens, cart_diet=cart.required_diet,
                                        cart_allergens=cart.extra_allergens)
    total = sum(line.dish.price * line.quantity for line in lines)
    issues = []
    for line in lines:
        for violation in check_dish(dish_dict(line.dish), constraints):
            issues.append({"code": violation.code, "message": f"{line.dish.name}: {violation.message}", "dish_id": line.dish.id})
    eta = None
    if restaurant is not None:
        if not is_open_now(restaurant.is_open, restaurant.open_hours, ctx.now, ctx.enforce_hours):
            issues.append({"code": "RESTAURANT_CLOSED", "message": f"{restaurant.name} is closed", "dish_id": None})
        if restaurant.city != user.city:
            issues.append({"code": "OUT_OF_DELIVERY_AREA", "message": f"{restaurant.name} is not in {user.city}", "dish_id": None})
        else:
            eta = order_eta([line.dish.prep_minutes for line in lines], distance_km(user, restaurant), ctx.speed_kmh)
    if total > user.budget:
        issues.append({"code": "OVER_BUDGET", "message": f"total {total} is above your budget {user.budget}", "dish_id": None})
    return {
        "restaurant_id": cart.restaurant_id if lines else None,
        "restaurant_name": restaurant.name if restaurant else None,
        "items": [{"dish_id": l.dish.id, "name": l.dish.name, "quantity": l.quantity, "unit_price": l.dish.price,
                   "line_total": l.dish.price * l.quantity, "prep_minutes": l.dish.prep_minutes} for l in lines],
        "total": total, "budget": user.budget, "active_diet": constraints.diet,
        "excluded_allergens": sorted(constraints.allergens), "eta_minutes": eta, "version": cart.version, "issues": issues,
    }


async def get_cart(session: AsyncSession, user: User, ctx: Context) -> dict:
    cart = (await session.execute(select(Cart).where(Cart.user_id == user.id))).scalar_one_or_none()
    if cart is None:  # nothing stored yet: show an empty cart without creating a row
        cart = Cart(user_id=user.id, restaurant_id=None, version=0, required_diet=None, extra_allergens=[])
    return await build_view(session, user, cart, ctx)


async def write_cart(session: AsyncSession, cart: Cart, quantities: dict[str, int], dishes: dict[str, Dish],
                 restaurant_id: str | None, diet: str | None, allergens: list[str]) -> None:
    """Make the stored cart equal `quantities`. Lines go first: the database refuses to move a cart to
    another restaurant while old lines still exist."""
    keep = list(quantities)
    await session.execute(delete(CartItem).where(CartItem.user_id == cart.user_id, CartItem.dish_id.not_in(keep) if keep else True))
    cart.restaurant_id = restaurant_id if quantities else None
    cart.required_diet = diet if quantities else None  # an emptied cart forgets its tightenings
    cart.extra_allergens = allergens if quantities else []
    cart.version += 1
    await session.flush()
    if quantities:
        rows = [{"user_id": cart.user_id, "dish_id": d, "restaurant_id": dishes[d].restaurant_id, "quantity": q}
                for d, q in quantities.items()]
        stmt = pg_insert(CartItem).values(rows)
        await session.execute(stmt.on_conflict_do_update(index_elements=["user_id", "dish_id"],
                                                         set_={"quantity": stmt.excluded.quantity}))
    await session.flush()


async def add_to_cart(session: AsyncSession, user: User, ctx: Context, req: AddToCartRequest) -> dict:
    cart = await lock_cart(session, user.id)  # from here until commit, this user's cart is ours alone
    lines = await load_lines(session, user.id)
    old = {l.dish.id: l.quantity for l in lines}
    dishes = {l.dish.id: l.dish for l in lines}

    # Removing a dish is always allowed and needs no checks; removing something absent is a harmless no-op.
    tightening = bool(req.diet or req.exclude_allergens)  # the caller asked for a stricter rule
    if req.mode == "set" and req.quantity == 0 and not req.replace_dish_id and not tightening:
        if req.dish_id in old:
            rest = {d: q for d, q in old.items() if d != req.dish_id}
            await write_cart(session, cart, rest, dishes, cart.restaurant_id, cart.required_diet, list(cart.extra_allergens))
        return await build_view(session, user, cart, ctx)

    row = (await session.execute(select(Dish, Restaurant).join(Restaurant, Dish.restaurant_id == Restaurant.id)
                                 .where(Dish.id == req.dish_id))).first()
    if row is None:
        raise CommerceError("NOT_FOUND", f"dish {req.dish_id} does not exist", status=404)
    dish, restaurant = row
    dishes[dish.id] = dish
    if req.restaurant_id and req.restaurant_id != dish.restaurant_id:
        raise CommerceError("RESTAURANT_MISMATCH", f"dish {dish.id} belongs to {dish.restaurant_id}, not {req.restaurant_id}")
    if req.replace_dish_id and req.replace_dish_id not in old:
        raise CommerceError("NOT_FOUND", f"{req.replace_dish_id} is not in your cart, so it cannot be replaced", status=404)

    replacing_cart = bool(lines) and cart.restaurant_id != dish.restaurant_id
    if replacing_cart and not req.replace_cart:
        raise CommerceError("DIFFERENT_RESTAURANT", "your cart holds dishes from another restaurant; "
                            "set replace_cart to start a new cart", current_restaurant_id=cart.restaurant_id)
    new = {} if replacing_cart else dict(old)
    cart_diet, cart_allergens = (None, []) if replacing_cart else (cart.required_diet, list(cart.extra_allergens))

    replaced_quantity = new.pop(req.replace_dish_id, None) if req.replace_dish_id else None
    quantity = req.quantity if req.quantity is not None else (replaced_quantity or 1)
    wanted = new.get(dish.id, 0) + quantity if req.mode == "add" else quantity
    if wanted > MAX_LINE_QUANTITY:
        raise CommerceError("QUANTITY_LIMIT", f"at most {MAX_LINE_QUANTITY} of one dish per order",
                            max_quantity=MAX_LINE_QUANTITY, would_be_quantity=wanted)
    if wanted:
        new[dish.id] = wanted
    else:
        new.pop(dish.id, None)

    increased = [d for d, q in new.items() if q > (0 if replacing_cart else old.get(d, 0))]
    constraints = effective_constraints(diet=user.diet, allergens=user.allergens, cart_diet=cart_diet,
                                        cart_allergens=cart_allergens, request_diet=req.diet,
                                        request_allergens=req.exclude_allergens)
    if increased:
        # The target restaurant must be open and in the user's city whenever something is added or increased.
        if not is_open_now(restaurant.is_open, restaurant.open_hours, ctx.now, ctx.enforce_hours):
            raise CommerceError("RESTAURANT_CLOSED", f"{restaurant.name} is closed", restaurant_id=restaurant.id)
        if restaurant.city != user.city:
            raise CommerceError("OUT_OF_DELIVERY_AREA", f"{restaurant.name} is in {restaurant.city}, you are in {user.city}",
                                restaurant_city=restaurant.city, user_city=user.city)
    if increased or tightening:
        # Every line that would be in the cart must pass: a newly asked-for restriction must also hold for what is
        # already there, even when the quantities do not change.
        for dish_id in sorted(new):
            violations = check_dish(dish_dict(dishes[dish_id]), constraints)
            if violations:
                v = violations[0]
                raise CommerceError(v.code, f"{dishes[dish_id].name}: {v.message}", dish_id=dish_id,
                                    reasons=[x.message for x in violations])

    old_total = 0 if replacing_cart else _total(old, dishes)  # a brand-new cart is judged on its own total
    new_total = _total(new, dishes)
    budget = min(user.budget, req.max_total) if req.max_total else user.budget  # a request can only lower it
    if new_total > old_total and new_total > budget:  # making the cart cheaper is always allowed
        raise CommerceError("OVER_BUDGET", f"total {new_total} would be above the budget {budget}",
                            would_be_total=new_total, budget=budget, profile_budget=user.budget,
                            exceeds_high_value_threshold=new_total > HIGH_VALUE_THRESHOLD)

    remember = increased or tightening  # restrictions the caller supplied are always remembered
    new_diet = stricter_diet(cart_diet, req.diet) if remember else cart_diet
    new_allergens = sorted(set(cart_allergens) | set(req.exclude_allergens)) if remember else cart_allergens
    restaurant_id = dish.restaurant_id if replacing_cart or not lines else cart.restaurant_id
    changed = (new != old or new_diet != cart.required_diet or new_allergens != list(cart.extra_allergens)
               or restaurant_id != cart.restaurant_id)
    if changed:
        await write_cart(session, cart, new, dishes, restaurant_id, new_diet, new_allergens)
    return await build_view(session, user, cart, ctx)


async def clear_cart(session: AsyncSession, user: User, ctx: Context) -> dict:
    cart = await lock_cart(session, user.id)
    lines = await load_lines(session, user.id)
    if lines or cart.required_diet or cart.extra_allergens:
        await write_cart(session, cart, {}, {}, None, None, [])
    return await build_view(session, user, cart, ctx)
