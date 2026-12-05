"""add attempts counter to link_sessions

Revision ID: 20261206_0020
Revises: 20261124_0015b
Create Date: 2026-12-06 03:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20261206_0020'
down_revision: Union[str, None] = '20261124_0015b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('link_sessions') as batch:
        batch.add_column(sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('link_sessions') as batch:
        batch.drop_column('attempts')
