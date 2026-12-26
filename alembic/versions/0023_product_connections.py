"""ball-and-socket connections chosen in Assisted mode

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-16 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import app.core.database


revision: str = '0023'
down_revision: Union[str, None] = '0022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('product_connections',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('product_model_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('plate', sa.Integer(), nullable=False),
    sa.Column('body_ids_json', sa.JSON(), nullable=False),
    sa.Column('appendage_ids_json', sa.JSON(), nullable=False),
    sa.Column('params_json', sa.JSON(), nullable=True),
    sa.Column('result_json', sa.JSON(), nullable=False),
    sa.Column('asset_sha256', sa.String(length=64), nullable=True),
    sa.Column('created_at', app.core.database.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['product_model_id'], ['product_models.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_product_connections_product_model_id', 'product_connections', ['product_model_id'])


def downgrade() -> None:
    op.drop_index('ix_product_connections_product_model_id', table_name='product_connections')
    op.drop_table('product_connections')
