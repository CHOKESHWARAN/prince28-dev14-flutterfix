"""add embedding_cache table

Revision ID: 0008_add_embedding_cache
Revises: 0007_add_chunks
Create Date: 2026-12-01 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0008_add_embedding_cache"
down_revision: str | Sequence[str] | None = "0007_add_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "embedding_cache",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("dims", sa.Integer(), nullable=False),
        sa.Column("vector", postgresql.ARRAY(sa.REAL()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("dims >= 1", name=op.f("ck_embedding_cache_dims_positive")),
        sa.PrimaryKeyConstraint("sha256", "model", "dims", name=op.f("pk_embedding_cache")),
    )
    op.create_index(
        op.f("ix_embedding_cache_model_dims"),
        "embedding_cache",
        ["model", "dims"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_embedding_cache_model_dims"), table_name="embedding_cache")
    op.drop_table("embedding_cache")
