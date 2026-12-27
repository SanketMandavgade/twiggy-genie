from fastapi import APIRouter, Depends, Path

from app.api.deps import commerce_context, committing, current_web_user, get_session
from app.schemas_commerce import AddToCartRequest, CartOut, SetQuantityRequest
from app.services import cart as service

# No user id anywhere: the cart is always the caller's own.
router = APIRouter(prefix="/api/cart", tags=["cart"])
DishPath = Path(pattern=r"^D\d{4}$")


@router.get("", response_model=CartOut)
async def view_cart(context=Depends(current_web_user), session=Depends(get_session), ctx=Depends(commerce_context)):
    return await service.get_cart(session, context.user, ctx)


@router.post("/items", response_model=CartOut)
async def add_item(body: AddToCartRequest, context=Depends(current_web_user), session=Depends(get_session),
                   ctx=Depends(commerce_context)):
    """Add, set, swap (replace_dish_id) or start a new cart (replace_cart). Same semantics as the MCP add_to_cart tool."""
    async with committing(session):
        return await service.add_to_cart(session, context.user, ctx, body)


@router.put("/items/{dish_id}", response_model=CartOut)
async def set_quantity(body: SetQuantityRequest, dish_id: str = DishPath, context=Depends(current_web_user),
                       session=Depends(get_session), ctx=Depends(commerce_context)):
    """Set an exact quantity; 0 removes the dish."""
    async with committing(session):
        return await service.add_to_cart(session, context.user, ctx,
                                         AddToCartRequest(dish_id=dish_id, quantity=body.quantity, mode="set"))


@router.delete("/items/{dish_id}", response_model=CartOut)
async def remove_item(dish_id: str = DishPath, context=Depends(current_web_user), session=Depends(get_session),
                      ctx=Depends(commerce_context)):
    async with committing(session):
        return await service.add_to_cart(session, context.user, ctx,
                                         AddToCartRequest(dish_id=dish_id, quantity=0, mode="set"))


@router.delete("", response_model=CartOut)
async def clear_cart(context=Depends(current_web_user), session=Depends(get_session), ctx=Depends(commerce_context)):
    async with committing(session):
        return await service.clear_cart(session, context.user, ctx)
