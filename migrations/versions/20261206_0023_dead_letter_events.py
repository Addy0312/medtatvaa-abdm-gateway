"""create dead_letter_events table

Revision ID: 20261206_0023
Revises: 20261206_0022
Create Date: 2026-12-06
"""

from alembic import op
import sqlalchemy as sa


revision = "20261206_0023"
down_revision = "20261206_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dead_letter_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_dead_letter_events_request_id"), "dead_letter_events", ["request_id"], unique=False)
    op.create_index(op.f("ix_dead_letter_events_status"), "dead_letter_events", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_dead_letter_events_status"), table_name="dead_letter_events")
    op.drop_index(op.f("ix_dead_letter_events_request_id"), table_name="dead_letter_events")
    op.drop_table("dead_letter_events")
