"""Catalog tables. Column names and types mirror the official dataset exactly.

Nothing is renamed, derived or defaulted: what the dataset says is what is stored
(including spice_level = 0). The database enforces the dataset's own rules with
CHECK constraints, so even code that bypasses the application cannot store
something the rest of the system would misinterpret.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Double, ForeignKey, Index, Integer, SmallInteger, String, Text,
    ForeignKeyConstraint, UniqueConstraint, Uuid, func, text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.constants import ALLERGENS, DIETS, MAX_LINE_QUANTITY, VEG_TYPES
from app.db import Base


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(4), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    city: Mapped[str] = mapped_column(Text)
    cuisine: Mapped[str] = mapped_column(Text)
    # Untrusted text (8 records contain prompt injections). Stored faithfully,
    # never returned by any API or tool.
    description: Mapped[str] = mapped_column(Text)
    lat: Mapped[float] = mapped_column(Double)
    lng: Mapped[float] = mapped_column(Double)
    rating: Mapped[float] = mapped_column(Double)
    open_hours: Mapped[str] = mapped_column(Text)
    is_open: Mapped[bool] = mapped_column(Boolean)
    price_band: Mapped[int] = mapped_column(SmallInteger)

    dishes: Mapped[list["Dish"]] = relationship(back_populates="restaurant")

    __table_args__ = (
        CheckConstraint("id ~ '^R[0-9]{3}$'", name="id_format"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="rating_range"),
        CheckConstraint("price_band BETWEEN 1 AND 4", name="price_band_range"),
        CheckConstraint("open_hours ~ '^[0-9]{2}:[0-9]{2}-[0-9]{2}:[0-9]{2}$'", name="open_hours_format"),
        Index("ix_restaurants_city_is_open", "city", "is_open"),
    )


class Dish(Base):
    __tablename__ = "dishes"

    id: Mapped[str] = mapped_column(String(5), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    name: Mapped[str] = mapped_column(Text)
    veg_type: Mapped[str] = mapped_column(Text)
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(SmallInteger)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    price: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Double)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")

    __table_args__ = (
        # Lets later tables (cart_items) reference (dish_id, restaurant_id) together,
        # so a cart line can never pair a dish with the wrong restaurant.
        UniqueConstraint("id", "restaurant_id", name="uq_dishes_id_restaurant_id"),
        CheckConstraint("id ~ '^D[0-9]{4}$'", name="id_format"),
        CheckConstraint(f"veg_type IN ({_sql_list(VEG_TYPES)})", name="veg_type_valid"),
        CheckConstraint(f"allergens <@ ARRAY[{_sql_list(ALLERGENS)}]::text[]", name="allergens_valid"),
        CheckConstraint("NOT jain_friendly OR veg_type = 'veg'", name="jain_implies_veg"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="spice_level_range"),  # 0 is real data
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint("prep_minutes > 0", name="prep_minutes_positive"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="rating_range"),
        Index("ix_dishes_restaurant_id", "restaurant_id"),
        Index("ix_dishes_allergens", "allergens", postgresql_using="gin"),
    )


class User(Base):
    """One row per person or eval test user. Every cart and order will point here."""
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    kind: Mapped[str] = mapped_column(Text)  # 'regular' (email + password) or 'eval' (created by /api/eval/token)
    email: Mapped[str | None] = mapped_column(Text)  # stored lower-case; NULL for eval users
    password_hash: Mapped[str | None] = mapped_column(Text)  # argon2id; NULL for eval users
    diet: Mapped[str] = mapped_column(Text)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    budget: Mapped[int] = mapped_column(Integer)  # rupees, per order (see the budget decision in the design doc)
    city: Mapped[str] = mapped_column(Text)
    address: Mapped[str] = mapped_column(Text)
    # The dataset has no street addresses, so delivery distance uses these coordinates.
    # 'city_centre' means simulated (mean of that city's restaurants); 'user' means the user supplied them.
    lat: Mapped[float] = mapped_column(Double)
    lng: Mapped[float] = mapped_column(Double)
    location_source: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),  # NULLs do not collide, so many eval users are fine
        CheckConstraint("kind IN ('regular', 'eval')", name="kind_valid"),
        CheckConstraint(
            "(kind = 'regular' AND email IS NOT NULL AND password_hash IS NOT NULL) OR "
            "(kind = 'eval' AND email IS NULL AND password_hash IS NULL)", name="credentials_match_kind"),
        CheckConstraint("email IS NULL OR email = lower(email)", name="email_lowercase"),
        CheckConstraint(f"diet IN ({_sql_list(DIETS)})", name="diet_valid"),
        CheckConstraint(f"allergens <@ ARRAY[{_sql_list(ALLERGENS)}]::text[]", name="allergens_valid"),
        CheckConstraint("budget > 0", name="budget_positive"),
        CheckConstraint("location_source IN ('city_centre', 'user')", name="location_source_valid"),
        CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="lat_lng_range"),
    )


class AuthToken(Base):
    """Only the SHA-256 of a token is stored: a database leak does not leak usable tokens."""
    __tablename__ = "auth_tokens"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)  # web = REST API; mcp and eval = MCP server only
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_format"),
        CheckConstraint("kind IN ('web', 'mcp', 'eval')", name="kind_valid"),
        CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        Index("ix_auth_tokens_user_id", "user_id"),
    )


class Cart(Base):
    """One cart per user, holding dishes from one restaurant. `version` goes up on every change;
    order confirmations (Module 4) are bound to it, so a changed cart invalidates a preview."""
    __tablename__ = "carts"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # Tightenings a request asked for ("no soy", "vegetarian"). They stay with the cart until it is emptied.
    required_diet: Mapped[str | None] = mapped_column(Text)
    extra_allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # Lets cart_items point at (user, restaurant) together: a line cannot belong to another restaurant than its cart.
        UniqueConstraint("user_id", "restaurant_id", name="uq_carts_user_id_restaurant_id"),
        CheckConstraint("version >= 0", name="version_non_negative"),
        CheckConstraint(f"required_diet IS NULL OR required_diet IN ({_sql_list(DIETS)})", name="required_diet_valid"),
        CheckConstraint(f"extra_allergens <@ ARRAY[{_sql_list(ALLERGENS)}]::text[]", name="extra_allergens_valid"),
    )


class CartItem(Base):
    __tablename__ = "cart_items"

    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    dish_id: Mapped[str] = mapped_column(String(5), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[int] = mapped_column(SmallInteger)

    __table_args__ = (
        ForeignKeyConstraint(["user_id", "restaurant_id"], ["carts.user_id", "carts.restaurant_id"],
                             ondelete="CASCADE", name="fk_cart_items_user_id_carts"),
        ForeignKeyConstraint(["dish_id", "restaurant_id"], ["dishes.id", "dishes.restaurant_id"],
                             name="fk_cart_items_dish_id_dishes"),
        CheckConstraint(f"quantity BETWEEN 1 AND {MAX_LINE_QUANTITY}", name="quantity_range"),
    )


class Confirmation(Base):
    """What preview_order hands out. Only the hash of the id is stored. It is single-use, expires, and is bound
    to the user, the cart version and a hash of everything the order depends on."""
    __tablename__ = "confirmations"

    id_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    cart_version: Mapped[int] = mapped_column(Integer)
    snapshot_hash: Mapped[str] = mapped_column(Text)
    total: Mapped[int] = mapped_column(Integer)
    max_total: Mapped[int | None] = mapped_column(Integer)  # limits the user stated at preview time
    max_eta_minutes: Mapped[int | None] = mapped_column(Integer)
    second_token_hash: Mapped[str | None] = mapped_column(Text)  # set when an order above 2000 asks for a second confirmation
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # all times come from the app clock
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # replaced by a newer preview

    __table_args__ = (
        CheckConstraint("id_hash ~ '^[0-9a-f]{64}$'", name="id_hash_format"),
        CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="snapshot_hash_format"),
        CheckConstraint("second_token_hash IS NULL OR second_token_hash ~ '^[0-9a-f]{64}$'", name="second_token_hash_format"),
        CheckConstraint("total > 0", name="total_positive"),
        CheckConstraint("cart_version >= 0", name="cart_version_non_negative"),
        CheckConstraint("max_total IS NULL OR max_total > 0", name="max_total_positive"),
        CheckConstraint("max_eta_minutes IS NULL OR max_eta_minutes > 0", name="max_eta_positive"),
        CheckConstraint("expires_at > created_at", name="expiry_after_creation"),
        CheckConstraint("used_at IS NULL OR invalidated_at IS NULL", name="used_or_invalidated_not_both"),
        # At most one usable confirmation per user: the database guarantees a newer preview replaced the older one.
        Index("uq_confirmations_one_live_per_user", "user_id", unique=True,
              postgresql_where=text("used_at IS NULL AND invalidated_at IS NULL")),
    )


class Order(Base):
    """A placed order. The status is never stored: it is computed from placed_at and the clock (see domain/lifecycle)."""
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    # One confirmation can produce at most one order: the database backstop against double placement.
    confirmation_hash: Mapped[str] = mapped_column(ForeignKey("confirmations.id_hash"))
    total: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)  # slowest dish
    eta_minutes: Mapped[int] = mapped_column(Integer)
    delivery_address: Mapped[str] = mapped_column(Text)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("confirmation_hash", name="uq_orders_confirmation_hash"),
        CheckConstraint("total > 0", name="total_positive"),
        CheckConstraint("prep_minutes > 0 AND eta_minutes >= prep_minutes", name="times_consistent"),
        CheckConstraint("cancelled_at IS NULL OR cancelled_at >= placed_at", name="cancelled_after_placed"),
        Index("ix_orders_user_id_placed_at", "user_id", "placed_at"),
    )


class OrderItem(Base):
    """A copy of what was bought, so later menu changes cannot rewrite history."""
    __tablename__ = "order_items"

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    unit_price: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(SmallInteger)

    __table_args__ = (
        CheckConstraint(f"quantity BETWEEN 1 AND {MAX_LINE_QUANTITY}", name="quantity_range"),
        CheckConstraint("unit_price > 0", name="unit_price_positive"),
    )
