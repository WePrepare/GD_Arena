"""topic briefs and the discussion format

Revision ID: 0009_briefs_and_format
Revises: 0008_arena_v2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_briefs_and_format"
down_revision: str | None = "0008_arena_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "gd_sessions",
        sa.Column("room_format", sa.String(16), nullable=False, server_default="open"),
    )
    op.create_table(
        "topic_briefs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("topic", sa.String(500), nullable=False, unique=True),
        sa.Column("facts", sa.Text(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("topic_briefs")
    op.drop_column("gd_sessions", "room_format")
