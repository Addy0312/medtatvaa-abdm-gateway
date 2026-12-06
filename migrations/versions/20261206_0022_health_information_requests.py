"""create health_information_requests table

Revision ID: 20261206_0022
Revises: 20261206_0021
Create Date: 2026-12-06
"""

from alembic import op
import sqlalchemy as sa


revision = "20261206_0022"
down_revision = "20261206_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "health_information_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("abdm_request_id", sa.String(length=36), nullable=False),
        sa.Column("abdm_transaction_id", sa.String(length=64), nullable=False),
        sa.Column("consent_id", sa.String(length=64), nullable=False),
        sa.Column("data_push_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("entries_pushed", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_health_information_requests_abdm_request_id"),
        "health_information_requests",
        ["abdm_request_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_health_information_requests_abdm_transaction_id"),
        "health_information_requests",
        ["abdm_transaction_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_health_information_requests_consent_id"),
        "health_information_requests",
        ["consent_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_health_information_requests_consent_id"), table_name="health_information_requests")
    op.drop_index(op.f("ix_health_information_requests_abdm_transaction_id"), table_name="health_information_requests")
    op.drop_index(op.f("ix_health_information_requests_abdm_request_id"), table_name="health_information_requests")
    op.drop_table("health_information_requests")
