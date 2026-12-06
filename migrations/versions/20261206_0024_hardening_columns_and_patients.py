"""Add request_hash, DLQ replay metadata, LinkSession display/hashed OTP, and patients table.

Revision ID: 20261206_0024
Revises: 20261206_0023
Create Date: 2026-12-06
"""

from alembic import op
import sqlalchemy as sa


revision = "20261206_0024"
down_revision = "20261206_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gateway_transactions", sa.Column("request_hash", sa.String(length=64), nullable=True))
    op.add_column("link_sessions", sa.Column("patient_display_name", sa.String(length=255), nullable=True))
    if op.get_context().dialect.name != "sqlite":
        op.alter_column(
            "link_sessions",
            "otp",
            existing_type=sa.String(length=16),
            type_=sa.String(length=64),
            existing_nullable=False,
        )
    else:
        # In online SQLite, widen column metadata via batch_alter_table; in offline --sql mode SQLite ignores VARCHAR lengths.
        if not op.get_context().as_sql:
            with op.batch_alter_table("link_sessions") as batch:
                batch.alter_column(
                    "otp",
                    existing_type=sa.String(length=16),
                    type_=sa.String(length=64),
                    existing_nullable=False,
                )

    op.add_column(
        "dead_letter_events",
        sa.Column("include_hip_id", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("dead_letter_events", sa.Column("headers_json", sa.Text(), nullable=True))

    op.create_table(
        "patients",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("local_patient_id", sa.String(length=64), nullable=False),
        sa.Column("abha_address", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("gender", sa.String(length=8), nullable=False),
        sa.Column("year_of_birth", sa.Integer(), nullable=False),
        sa.Column("mobile", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_patients_local_patient_id", "patients", ["local_patient_id"], unique=True)
    op.create_index("ix_patients_abha_address", "patients", ["abha_address"], unique=False)
    op.create_index("ix_patients_mobile", "patients", ["mobile"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_patients_mobile", table_name="patients")
    op.drop_index("ix_patients_abha_address", table_name="patients")
    op.drop_index("ix_patients_local_patient_id", table_name="patients")
    op.drop_table("patients")

    with op.batch_alter_table("dead_letter_events") as batch:
        batch.drop_column("headers_json")
        batch.drop_column("include_hip_id")

    if op.get_context().dialect.name != "sqlite":
        op.alter_column(
            "link_sessions",
            "otp",
            existing_type=sa.String(length=64),
            type_=sa.String(length=16),
            existing_nullable=False,
        )
        op.drop_column("link_sessions", "patient_display_name")
    else:
        with op.batch_alter_table("link_sessions") as batch:
            batch.alter_column(
                "otp",
                existing_type=sa.String(length=64),
                type_=sa.String(length=16),
                existing_nullable=False,
            )
            batch.drop_column("patient_display_name")

    with op.batch_alter_table("gateway_transactions") as batch:
        batch.drop_column("request_hash")
