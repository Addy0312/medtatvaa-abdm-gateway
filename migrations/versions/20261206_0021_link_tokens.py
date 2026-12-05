"""create link_tokens table

Revision ID: 20261206_0021
Revises: 20261206_0020
Create Date: 2026-12-06 04:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20261206_0021'
down_revision: Union[str, None] = '20261206_0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'link_tokens',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('abha_address', sa.String(length=128), nullable=False),
        sa.Column('link_token', sa.Text(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('CURRENT_TIMESTAMP'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_link_tokens_abha_address'), 'link_tokens', ['abha_address'], unique=True)


def downgrade() -> None:
    op.drop_index(op.f('ix_link_tokens_abha_address'), table_name='link_tokens')
    op.drop_table('link_tokens')
