from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app.api.deps import commerce_context, current_web_user, get_session
from app.domain.vocab import tighten_request
from app.schemas_commerce import MenuOut, SearchOut
from app.services import catalog

router = APIRouter(prefix="/api/restaurants", tags=["catalog"])


def tighten(diet: str | None, veg: bool, exclude_allergens: list[str]) -> tuple[str | None, list[str]]:
    try:
        return tighten_request(diet, veg, exclude_allergens)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("", response_model=SearchOut)
async def search_restaurants(
    q: str | None = Query(None, max_length=100), cuisine: str | None = Query(None, max_length=40),
    veg: bool = Query(False, description="true: vegetarian dishes only"), diet: str | None = None,
    exclude_allergens: list[str] = Query(default=[]), max_price: int | None = Query(None, gt=0),
    min_rating: float | None = Query(None, ge=0, le=5), min_spice: int | None = Query(None, ge=0, le=5),
    max_eta: int | None = Query(None, gt=0, description="minutes: preparation + travel"),
    include_closed: bool = False, limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0),
    context=Depends(current_web_user), session=Depends(get_session), ctx=Depends(commerce_context),
):
    request_diet, allergens = tighten(diet, veg, exclude_allergens)
    filters = catalog.SearchFilters(q=q, cuisine=cuisine, request_diet=request_diet, request_allergens=allergens,
                                    max_price=max_price, min_rating=min_rating, min_spice=min_spice, max_eta=max_eta,
                                    include_closed=include_closed, limit=limit, offset=offset)
    return await catalog.search_restaurants(session, context.user, filters, ctx)


@router.get("/{restaurant_id}/menu", response_model=MenuOut)
async def menu(
    restaurant_id: str = Path(pattern=r"^R\d{3}$"), veg: bool = False, diet: str | None = None,
    exclude_allergens: list[str] = Query(default=[]), max_price: int | None = Query(None, gt=0),
    min_spice: int | None = Query(None, ge=0, le=5),
    context=Depends(current_web_user), session=Depends(get_session), ctx=Depends(commerce_context),
):
    request_diet, allergens = tighten(diet, veg, exclude_allergens)
    return await catalog.get_menu(session, context.user, restaurant_id, ctx, request_diet=request_diet,
                                  request_allergens=allergens, max_price=max_price, min_spice=min_spice)
