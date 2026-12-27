"""Restaurant search and menus. Every dish passes check_dish() before it is shown, so a user
never even sees a dish that breaks their diet or allergens."""
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.eta import dish_eta, travel_minutes
from app.domain.geo import haversine_km
from app.domain.hours import is_open_now
from app.domain.rules import Constraints, check_dish, effective_constraints
from app.errors import CommerceError
from app.models import Dish, Restaurant, User

MATCHING_DISHES_SHOWN = 5


@dataclass
class Context:
    """Per-request facts the services need: speed, hours policy and the current time."""
    speed_kmh: float
    enforce_hours: bool
    now: datetime
    confirmation_ttl_seconds: int = 300
    order_sim_speed: float = 1.0


def make_context(settings, clock) -> Context:
    """The same Context for REST requests and MCP tool calls."""
    return Context(speed_kmh=settings.travel_speed_kmh, enforce_hours=settings.enforce_open_hours, now=clock(),
                   confirmation_ttl_seconds=settings.confirmation_ttl_seconds, order_sim_speed=settings.order_sim_speed)


@dataclass
class SearchFilters:
    q: str | None = None
    cuisine: str | None = None
    request_diet: str | None = None
    request_allergens: list[str] = field(default_factory=list)
    max_price: int | None = None
    min_rating: float | None = None
    min_spice: int | None = None
    max_eta: int | None = None
    include_closed: bool = False
    limit: int = 10
    offset: int = 0


def dish_dict(dish: Dish) -> dict:
    return {"veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly, "allergens": dish.allergens}


def user_constraints(user: User, request_diet: str | None = None, request_allergens=()) -> Constraints:
    return effective_constraints(diet=user.diet, allergens=user.allergens,
                                 request_diet=request_diet, request_allergens=request_allergens)


def distance_km(user: User, restaurant: Restaurant) -> float:
    return haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)


def dish_view(dish: Dish, eta: int | None) -> dict:
    return {"dish_id": dish.id, "restaurant_id": dish.restaurant_id, "name": dish.name, "price": dish.price,
            "veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly, "spice_level": dish.spice_level,
            "allergens": list(dish.allergens), "prep_minutes": dish.prep_minutes, "rating": dish.rating,
            "eta_minutes": eta}


async def search_restaurants(session: AsyncSession, user: User, f: SearchFilters, ctx: Context) -> dict:
    constraints = user_constraints(user, f.request_diet, f.request_allergens)
    query = (select(Dish, Restaurant).join(Restaurant, Dish.restaurant_id == Restaurant.id)
             .where(Restaurant.city == user.city))  # we only deliver within the user's city
    if f.cuisine:
        query = query.where(func.lower(Restaurant.cuisine) == f.cuisine.strip().lower())
    if f.min_rating is not None:
        query = query.where(Restaurant.rating >= f.min_rating)
    if f.max_price is not None:
        query = query.where(Dish.price <= f.max_price)
    if f.min_spice is not None:
        query = query.where(Dish.spice_level >= f.min_spice)
    rows = (await session.execute(query)).all()

    needle = f.q.strip().lower() if f.q else None  # plain substring match in Python: no LIKE wildcards to escape
    grouped: dict[str, dict] = {}
    for dish, restaurant in rows:
        open_now = is_open_now(restaurant.is_open, restaurant.open_hours, ctx.now, ctx.enforce_hours)
        if not open_now and not f.include_closed:
            continue
        if check_dish(dish_dict(dish), constraints):  # the safety rule: anything doubtful is never shown
            continue
        if needle and needle not in dish.name.lower() and needle not in restaurant.name.lower():
            continue
        entry = grouped.get(restaurant.id)
        if entry is None:
            dist = distance_km(user, restaurant)
            entry = grouped[restaurant.id] = {"restaurant": restaurant, "open": open_now, "dist": dist, "dishes": []}
        eta = dish_eta(dish.prep_minutes, entry["dist"], ctx.speed_kmh)
        if f.max_eta is not None and eta > f.max_eta:
            continue
        entry["dishes"].append((dish, eta))

    results = []
    for entry in grouped.values():
        if not entry["dishes"]:
            continue
        r, dishes = entry["restaurant"], sorted(entry["dishes"], key=lambda d: (-d[0].rating, d[0].price, d[0].id))
        results.append({
            "restaurant_id": r.id, "name": r.name, "city": r.city, "cuisine": r.cuisine, "rating": r.rating,
            "price_band": r.price_band, "is_open": entry["open"], "open_hours": r.open_hours,
            "distance_km": round(entry["dist"], 2), "eta_minutes": min(eta for _, eta in dishes),
            "matching_dishes": [dish_view(d, eta) for d, eta in dishes[:MATCHING_DISHES_SHOWN]],
            "matching_dish_count": len(dishes)})
    results.sort(key=lambda r: (-r["rating"], r["eta_minutes"], r["restaurant_id"]))
    return {"restaurants": results[f.offset:f.offset + f.limit], "total": len(results), "limit": f.limit, "offset": f.offset}


async def get_menu(session: AsyncSession, user: User, restaurant_id: str, ctx: Context, *,
                   request_diet: str | None = None, request_allergens=(), max_price: int | None = None,
                   min_spice: int | None = None) -> dict:
    restaurant = await session.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise CommerceError("NOT_FOUND", f"restaurant {restaurant_id} does not exist", status=404)
    constraints = user_constraints(user, request_diet, request_allergens)
    deliverable = restaurant.city == user.city
    dist = distance_km(user, restaurant)
    dishes = (await session.execute(select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id))).scalars().all()

    shown, hidden = [], 0
    for dish in dishes:
        if check_dish(dish_dict(dish), constraints):
            hidden += 1
            continue
        if (max_price is not None and dish.price > max_price) or (min_spice is not None and dish.spice_level < min_spice):
            continue
        shown.append(dish_view(dish, dish_eta(dish.prep_minutes, dist, ctx.speed_kmh) if deliverable else None))
    return {"restaurant_id": restaurant.id, "name": restaurant.name, "city": restaurant.city, "cuisine": restaurant.cuisine,
            "is_open": is_open_now(restaurant.is_open, restaurant.open_hours, ctx.now, ctx.enforce_hours),
            "deliverable": deliverable,
            "eta_minutes": (min((d["eta_minutes"] for d in shown), default=None) if deliverable else None),
            "dishes": shown, "hidden_count": hidden}
