"""Add chain preparation table

Revision ID: 7e3a9c1d4b20
Revises: 0bd252b206fb
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from open_webui.migrations.util import get_existing_tables

revision: str = '7e3a9c1d4b20'
down_revision: Union[str, None] = '0bd252b206fb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    existing_tables = set(get_existing_tables())

    if 'chain_preparation' not in existing_tables:
        op.create_table(
            'chain_preparation',
            sa.Column('id', sa.Text(), nullable=False, primary_key=True),
            sa.Column('user_id', sa.Text(), nullable=False),
            sa.Column('mode', sa.Text(), nullable=False),
            sa.Column('status', sa.Text(), nullable=False),
            sa.Column('data', sa.JSON(), nullable=False),
            sa.Column('created_at', sa.BigInteger(), nullable=False),
            sa.Column('updated_at', sa.BigInteger(), nullable=False),
        )
        op.create_index(
            'ix_chain_preparation_user_status',
            'chain_preparation',
            ['user_id', 'status'],
        )
        op.create_index(
            'ix_chain_preparation_updated_at',
            'chain_preparation',
            ['updated_at'],
        )


def downgrade() -> None:
    op.drop_index('ix_chain_preparation_updated_at', table_name='chain_preparation')
    op.drop_index('ix_chain_preparation_user_status', table_name='chain_preparation')
    op.drop_table('chain_preparation')
