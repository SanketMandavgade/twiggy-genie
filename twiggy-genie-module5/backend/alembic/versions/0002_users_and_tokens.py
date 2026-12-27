"""users and auth tokens

Revision ID: 0002
Revises: 0001

Frozen vocabularies, as in 0001. Names wrapped in op.f() for the same reason.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

ALLERGENS = "'dairy', 'gluten', 'soy', 'peanut', 'tree_nut', 'egg', 'shellfish'"
DIETS = "'veg', 'jain', 'eggetarian', 'nonveg'"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("diet", sa.Text(), nullable=False),
        sa.Column("allergens", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("budget", sa.Integer(), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("lat", sa.Double(), nullable=False),
        sa.Column("lng", sa.Double(), nullable=False),
        sa.Column("location_source", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
        sa.CheckConstraint("kind IN ('regular', 'eval')", name=op.f("ck_users_kind_valid")),
        sa.CheckConstraint(
            "(kind = 'regular' AND email IS NOT NULL AND password_hash IS NOT NULL) OR "
            "(kind = 'eval' AND email IS NULL AND password_hash IS NULL)", name=op.f("ck_users_credentials_match_kind")),
        sa.CheckConstraint("email IS NULL OR email = lower(email)", name=op.f("ck_users_email_lowercase")),
        sa.CheckConstraint(f"diet IN ({DIETS})", name=op.f("ck_users_diet_valid")),
        sa.CheckConstraint(f"allergens <@ ARRAY[{ALLERGENS}]::text[]", name=op.f("ck_users_allergens_valid")),
        sa.CheckConstraint("budget > 0", name=op.f("ck_users_budget_positive")),
        sa.CheckConstraint("location_source IN ('city_centre', 'user')", name=op.f("ck_users_location_source_valid")),
        sa.CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name=op.f("ck_users_lat_lng_range")),
    )
    op.create_table(
        "auth_tokens",
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_auth_tokens")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name=op.f("fk_auth_tokens_user_id_users")),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_auth_tokens_token_hash_format")),
        sa.CheckConstraint("kind IN ('web', 'mcp', 'eval')", name=op.f("ck_auth_tokens_kind_valid")),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_auth_tokens_expiry_after_creation")),
    )
    op.create_index(op.f("ix_auth_tokens_user_id"), "auth_tokens", ["user_id"])


def downgrade() -> None:
    op.drop_table("auth_tokens")
    op.drop_table("users")
