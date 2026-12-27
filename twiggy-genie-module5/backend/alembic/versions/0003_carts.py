"""carts and cart items

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

ALLERGENS = "'dairy', 'gluten', 'soy', 'peanut', 'tree_nut', 'egg', 'shellfish'"
DIETS = "'veg', 'jain', 'eggetarian', 'nonveg'"


def upgrade() -> None:
    op.create_table(
        "carts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.String(4), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("required_diet", sa.Text(), nullable=True),
        sa.Column("extra_allergens", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_carts")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name=op.f("fk_carts_user_id_users")),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], name=op.f("fk_carts_restaurant_id_restaurants")),
        sa.UniqueConstraint("user_id", "restaurant_id", name=op.f("uq_carts_user_id_restaurant_id")),
        sa.CheckConstraint("version >= 0", name=op.f("ck_carts_version_non_negative")),
        sa.CheckConstraint(f"required_diet IS NULL OR required_diet IN ({DIETS})", name=op.f("ck_carts_required_diet_valid")),
        sa.CheckConstraint(f"extra_allergens <@ ARRAY[{ALLERGENS}]::text[]", name=op.f("ck_carts_extra_allergens_valid")),
    )
    op.create_table(
        "cart_items",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("dish_id", sa.String(5), nullable=False),
        sa.Column("restaurant_id", sa.String(4), nullable=False),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "dish_id", name=op.f("pk_cart_items")),
        sa.ForeignKeyConstraint(["user_id", "restaurant_id"], ["carts.user_id", "carts.restaurant_id"],
                                ondelete="CASCADE", name=op.f("fk_cart_items_user_id_carts")),
        sa.ForeignKeyConstraint(["dish_id", "restaurant_id"], ["dishes.id", "dishes.restaurant_id"],
                                name=op.f("fk_cart_items_dish_id_dishes")),
        sa.CheckConstraint("quantity BETWEEN 1 AND 20", name=op.f("ck_cart_items_quantity_range")),
    )


def downgrade() -> None:
    op.drop_table("cart_items")
    op.drop_table("carts")
