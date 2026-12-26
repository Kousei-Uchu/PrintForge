"""product collections, where each asset was downloaded from

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-16 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0022'
down_revision: Union[str, None] = '0021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('products') as b:
        b.add_column(sa.Column('collections_json', sa.JSON(), nullable=True))
    with op.batch_alter_table('assets') as b:
        b.add_column(sa.Column('source_host', sa.String(length=253), nullable=True))
        b.add_column(sa.Column('source_url', sa.Text(), nullable=True))
        b.add_column(sa.Column('referrer_url', sa.Text(), nullable=True))
        b.add_column(sa.Column('source_checked_at', sa.DateTime(timezone=True), nullable=True))
        b.create_index('ix_assets_source_host', ['source_host'])


def downgrade() -> None:
    with op.batch_alter_table('assets') as b:
        b.drop_index('ix_assets_source_host')
        for c in ('source_checked_at', 'referrer_url', 'source_url', 'source_host'):
            b.drop_column(c)
    with op.batch_alter_table('products') as b:
        b.drop_column('collections_json')
