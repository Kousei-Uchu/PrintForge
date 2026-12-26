"""consumables list

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-13 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import app.core.database
import app.models.product


revision: str = '0021'
down_revision: Union[str, None] = '0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('consumables',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('category', sa.String(length=60), nullable=True),
    sa.Column('url', sa.String(length=1000), nullable=True),
    sa.Column('image_url', sa.String(length=1000), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('lifetime_print_hours', sa.Float(), nullable=True),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('created_at', app.core.database.UTCDateTime(), nullable=False),
    sa.Column('updated_at', app.core.database.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('consumable_options',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('consumable_id', sa.Integer(), nullable=False),
    sa.Column('label', sa.String(length=200), nullable=True),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('total_cost', app.models.product.DecimalText(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('url', sa.String(length=1000), nullable=True),
    sa.Column('is_selected', sa.Boolean(), nullable=False),
    sa.Column('created_at', app.core.database.UTCDateTime(), nullable=False),
    sa.Column('updated_at', app.core.database.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['consumable_id'], ['consumables.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('consumable_options', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_consumable_options_consumable_id'), ['consumable_id'], unique=False)
    op.create_table('consumable_stock_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('consumable_id', sa.Integer(), nullable=False),
    sa.Column('delta', sa.Integer(), nullable=False),
    sa.Column('reason', sa.String(length=24), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_at', app.core.database.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['consumable_id'], ['consumables.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('consumable_stock_entries', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_consumable_stock_entries_consumable_id'), ['consumable_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_consumable_stock_entries_created_at'), ['created_at'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('consumable_stock_entries', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_consumable_stock_entries_created_at'))
        batch_op.drop_index(batch_op.f('ix_consumable_stock_entries_consumable_id'))
    op.drop_table('consumable_stock_entries')
    with op.batch_alter_table('consumable_options', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_consumable_options_consumable_id'))
    op.drop_table('consumable_options')
    op.drop_table('consumables')
