import uuid

from fastapi import APIRouter, Body, Depends, Query, Response

from app.api.deps import commerce_context, committing, current_web_user, get_session
from app.schemas_orders import OrderOut, PlaceOut, PlaceRequest, PreviewOut, PreviewRequest
from app.services import orders as service

# Every order route works on the token holder's own orders; no user id is accepted anywhere.
router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("/preview", response_model=PreviewOut)
async def preview(body: PreviewRequest | None = Body(None), context=Depends(current_web_user),
                  session=Depends(get_session), ctx=Depends(commerce_context)):
    """Validate the cart and return a single-use confirmation id. Nothing is ordered yet."""
    body = body or PreviewRequest()
    async with committing(session):
        return await service.preview_order(session, context.user, ctx, body.max_total, body.max_eta_minutes)


@router.post("", response_model=PlaceOut)
async def place(body: PlaceRequest, response: Response, context=Depends(current_web_user),
                session=Depends(get_session), ctx=Depends(commerce_context)):
    """201 when the order is placed. 200 with SECOND_CONFIRMATION_REQUIRED when the total is above ₹2,000."""
    async with committing(session):
        result = await service.place_order(session, context.user, ctx, body.confirmation_id, body.second_confirmation_token)
    if result["status"] == "PLACED":
        response.status_code = 201
    return result


@router.get("", response_model=list[OrderOut])
async def list_orders(limit: int = Query(20, ge=1, le=100), context=Depends(current_web_user),
                      session=Depends(get_session), ctx=Depends(commerce_context)):
    return await service.list_orders(session, context.user, ctx, limit)


@router.get("/{order_id}", response_model=OrderOut)
async def track(order_id: uuid.UUID, context=Depends(current_web_user), session=Depends(get_session),
                ctx=Depends(commerce_context)):
    return await service.track_order(session, context.user, ctx, order_id)


@router.post("/{order_id}/cancel", response_model=OrderOut)
async def cancel(order_id: uuid.UUID, context=Depends(current_web_user), session=Depends(get_session),
                 ctx=Depends(commerce_context)):
    """Allowed only while the order is PLACED or ACCEPTED (the first 3 minutes). Cancelling twice is harmless."""
    async with committing(session):
        return await service.cancel_order(session, context.user, ctx, order_id)
