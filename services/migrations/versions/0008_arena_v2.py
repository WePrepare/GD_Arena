"""event log, coaching, privacy, booking and the new session columns

Revision ID: 0008_arena_v2
Revises: 0007_trace_tree_and_datasets
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_arena_v2"
down_revision: str | None = "0007_trace_tree_and_datasets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> dict[str, list[sa.Column]]:
    return {
        "gd_sessions": [
            sa.Column("seed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("assessed", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("fill_with_ai", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("college_id", sa.String(40), nullable=True),
            sa.Column("parent_session_id", sa.Uuid(), nullable=True),
            sa.Column("retry_from_seconds", sa.Float(), nullable=True),
            sa.Column("focus_skill", sa.String(24), nullable=True),
            sa.Column("drill_id", sa.Uuid(), nullable=True),
        ],
        "users": [sa.Column("college_id", sa.String(40), nullable=True)],
        "evaluation_jobs": [sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True)],
        "transcript_segments": [
            sa.Column("pass_no", sa.Integer(), nullable=False, server_default="1")
        ],
    }


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _ref(name: str, target: str, ondelete: str, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable
    )


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    for table, columns in _columns().items():
        for column in columns:
            op.add_column(table, column)
    op.create_table(
        "session_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _ref("session_id", "gd_sessions.id", "CASCADE"),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("actor", sa.String(8), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        _created(),
    )
    op.create_table(
        "drills",
        _id(),
        _ref("user_id", "users.id", "CASCADE"),
        _ref("source_session_id", "gd_sessions.id", "SET NULL", nullable=True),
        sa.Column("skill", sa.String(24), nullable=False),
        sa.Column("instructions", sa.String(600), nullable=False),
        sa.Column("pass_mark", sa.Float(), nullable=False),
        sa.Column("moments", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("result", sa.Float(), nullable=True),
        _created(),
    )
    op.create_table(
        "consents",
        _id(),
        _ref("user_id", "users.id", "CASCADE"),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        _ref("session_id", "gd_sessions.id", "CASCADE", nullable=True),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
    )
    op.create_table(
        "review_requests",
        _id(),
        _ref("user_id", "users.id", "CASCADE"),
        _ref("session_id", "gd_sessions.id", "CASCADE"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("evaluation_version", sa.Integer(), nullable=False),
        _created(),
    )
    op.create_table(
        "booking_slots",
        _id(),
        sa.Column("college_id", sa.String(40), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seats", sa.Integer(), nullable=False),
        sa.Column("topic", sa.Text(), nullable=False),
        _ref("created_by", "users.id", "CASCADE"),
        _ref("session_id", "gd_sessions.id", "SET NULL", nullable=True),
        _created(),
    )
    op.create_table(
        "bookings",
        _id(),
        _ref("slot_id", "booking_slots.id", "CASCADE"),
        _ref("user_id", "users.id", "CASCADE"),
        _created(),
        sa.UniqueConstraint("slot_id", "user_id", name="uq_booking_slot_user"),
    )
    for table, column in (
        ("session_events", "session_id"),
        ("drills", "user_id"),
        ("consents", "user_id"),
        ("review_requests", "user_id"),
        ("review_requests", "session_id"),
        ("booking_slots", "college_id"),
        ("booking_slots", "created_by"),
        ("bookings", "slot_id"),
        ("bookings", "user_id"),
    ):
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table in (
        "bookings",
        "booking_slots",
        "review_requests",
        "consents",
        "drills",
        "session_events",
    ):
        op.drop_table(table)
    for table, columns in _columns().items():
        for column in columns:
            op.drop_column(table, column.name)
