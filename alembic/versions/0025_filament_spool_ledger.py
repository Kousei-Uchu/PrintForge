"""filament spool ledger (spool types + individual spools)

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-21
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'spool_types',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=200), nullable=False, unique=True),
        sa.Column('manufacturer', sa.String(length=100), nullable=True),
        sa.Column('material', sa.String(length=64), nullable=True),
        sa.Column('empty_weight_g', sa.Float(), nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        'filament_spools',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('filament_id', sa.Integer(), sa.ForeignKey('filaments.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('spool_type_id', sa.Integer(), sa.ForeignKey('spool_types.id', ondelete='SET NULL'), nullable=True),
        sa.Column('barcode', sa.String(length=128), nullable=True),
        sa.Column('label', sa.String(length=200), nullable=True),
        sa.Column('gross_weight_g', sa.Float(), nullable=True),
        sa.Column('tare_weight_g', sa.Float(), nullable=True),
        sa.Column('net_weight_g', sa.Float(), nullable=True),
        sa.Column('initial_net_weight_g', sa.Float(), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='sealed'),
        sa.Column('location', sa.String(length=200), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('last_weighed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('opened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_filament_spools_filament_id', 'filament_spools', ['filament_id'])
    op.create_index('ix_filament_spools_spool_type_id', 'filament_spools', ['spool_type_id'])
    op.create_index('ix_filament_spools_barcode', 'filament_spools', ['barcode'], unique=True)
    op.create_index('ix_filament_spools_status', 'filament_spools', ['status'])


def downgrade() -> None:
    op.drop_index('ix_filament_spools_status', table_name='filament_spools')
    op.drop_index('ix_filament_spools_barcode', table_name='filament_spools')
    op.drop_index('ix_filament_spools_spool_type_id', table_name='filament_spools')
    op.drop_index('ix_filament_spools_filament_id', table_name='filament_spools')
    op.drop_table('filament_spools')
    op.drop_table('spool_types')
