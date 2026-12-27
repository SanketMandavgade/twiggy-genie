from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from app.constants import MAX_LINE_QUANTITY
from app.schemas import Allergens, Budget, Diet, StrictModel, _whole_number

DishId = Annotated[str, Field(pattern=r"^D\d{4}$")]
RestaurantId = Annotated[str, Field(pattern=r"^R\d{3}$")]
Quantity = Annotated[int, BeforeValidator(_whole_number), Field(ge=0, le=MAX_LINE_QUANTITY)]


class DishOut(BaseModel):
    dish_id: str
    restaurant_id: str
    name: str
    price: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    prep_minutes: int
    rating: float
    eta_minutes: int | None  # None when the restaurant is outside the user's city


class RestaurantOut(BaseModel):  # note: there is deliberately no description field
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    distance_km: float
    eta_minutes: int | None
    matching_dishes: list[DishOut]
    matching_dish_count: int


class SearchOut(BaseModel):
    restaurants: list[RestaurantOut]
    total: int
    limit: int
    offset: int


class MenuOut(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    is_open: bool
    deliverable: bool  # same city as the user
    eta_minutes: int | None
    dishes: list[DishOut]
    hidden_count: int  # dishes hidden because they break the user's diet or allergens


class LineOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    prep_minutes: int


class IssueOut(BaseModel):
    code: str
    message: str
    dish_id: str | None = None


class CartOut(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[LineOut]
    total: int
    budget: int
    active_diet: str
    excluded_allergens: list[str]
    eta_minutes: int | None
    version: int
    issues: list[IssueOut]  # why this cart could not be ordered right now (empty = fine)


class AddToCartRequest(StrictModel):
    dish_id: DishId
    quantity: Quantity | None = None  # default 1, or the replaced line's quantity in a swap
    mode: Literal["add", "set"] = "add"
    replace_dish_id: DishId | None = None
    replace_cart: bool = False
    restaurant_id: RestaurantId | None = None
    diet: Diet | None = None
    exclude_allergens: Allergens = []
    max_total: Budget | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if self.mode == "add" and self.quantity == 0:
            raise ValueError("quantity 0 is only valid with mode 'set' (that removes the dish)")
        if self.replace_dish_id == self.dish_id:
            raise ValueError("replace_dish_id must differ from dish_id")
        return self


class SetQuantityRequest(StrictModel):
    quantity: Quantity
