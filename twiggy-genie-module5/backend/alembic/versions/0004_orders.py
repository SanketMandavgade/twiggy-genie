"""confirmations, orders and order items

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "confirmations",
        sa.Column("id_hash", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("snapshot_hash", sa.Text(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("max_total", sa.Integer(), nullable=True),
        sa.Column("max_eta_minutes", sa.Integer(), nullable=True),
        sa.Column("second_token_hash", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id_hash", name=op.f("pk_confirmations")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name=op.f("fk_confirmations_user_id_users")),
        sa.CheckConstraint("id_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_confirmations_id_hash_format")),
        sa.CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_confirmations_snapshot_hash_format")),
        sa.CheckConstraint("second_token_hash IS NULL OR second_token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_confirmations_second_token_hash_format")),
        sa.CheckConstraint("total > 0", name=op.f("ck_confirmations_total_positive")),
        sa.CheckConstraint("cart_version >= 0", name=op.f("ck_confirmations_cart_version_non_negative")),
        sa.CheckConstraint("max_total IS NULL OR max_total > 0", name=op.f("ck_confirmations_max_total_positive")),
        sa.CheckConstraint("max_eta_minutes IS NULL OR max_eta_minutes > 0", name=op.f("ck_confirmations_max_eta_positive")),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_confirmations_expiry_after_creation")),
        sa.CheckConstraint("used_at IS NULL OR invalidated_at IS NULL", name=op.f("ck_confirmations_used_or_invalidated_not_both")),
    )
    op.create_index("uq_confirmations_one_live_per_user", "confirmations", ["user_id"], unique=True,
                    postgresql_where=sa.text("used_at IS NULL AND invalidated_at IS NULL"))

    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.String(4), nullable=False),
        sa.Column("confirmation_hash", sa.Text(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("prep_minutes", sa.Integer(), nullable=False),
        sa.Column("eta_minutes", sa.Integer(), nullable=False),
        sa.Column("delivery_address", sa.Text(), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name=op.f("fk_orders_user_id_users")),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], name=op.f("fk_orders_restaurant_id_restaurants")),
        sa.ForeignKeyConstraint(["confirmation_hash"], ["confirmations.id_hash"], name=op.f("fk_orders_confirmation_hash_confirmations")),
        sa.UniqueConstraint("confirmation_hash", name=op.f("uq_orders_confirmation_hash")),
        sa.CheckConstraint("total > 0", name=op.f("ck_orders_total_positive")),
        sa.CheckConstraint("prep_minutes > 0 AND eta_minutes >= prep_minutes", name=op.f("ck_orders_times_consistent")),
        sa.CheckConstraint("cancelled_at IS NULL OR cancelled_at >= placed_at", name=op.f("ck_orders_cancelled_after_placed")),
    )
    op.create_index("ix_orders_user_id_placed_at", "orders", ["user_id", "placed_at"])

    op.create_table(
        "order_items",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("dish_id", sa.String(5), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("unit_price", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.PrimaryKeyConstraint("order_id", "dish_id", name=op.f("pk_order_items")),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE", name=op.f("fk_order_items_order_id_orders")),
        sa.ForeignKeyConstraint(["dish_id"], ["dishes.id"], name=op.f("fk_order_items_dish_id_dishes")),
        sa.CheckConstraint("quantity BETWEEN 1 AND 20", name=op.f("ck_order_items_quantity_range")),
        sa.CheckConstraint("unit_price > 0", name=op.f("ck_order_items_unit_price_positive")),
    )


def downgrade() -> None:
    op.drop_table("order_items")
    op.drop_table("orders")
    op.drop_table("confirmations")
