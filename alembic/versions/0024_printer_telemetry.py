"""printer telemetry (connection + total print time)

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-21
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('printers') as batch_op:
        batch_op.add_column(sa.Column('connection_type', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('connection_url', sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column('connection_config_json', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('total_print_seconds', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('telemetry_last_synced_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('telemetry_last_error', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('printers') as batch_op:
        batch_op.drop_column('telemetry_last_error')
        batch_op.drop_column('telemetry_last_synced_at')
        batch_op.drop_column('total_print_seconds')
        batch_op.drop_column('connection_config_json')
        batch_op.drop_column('connection_url')
        batch_op.drop_column('connection_type')
