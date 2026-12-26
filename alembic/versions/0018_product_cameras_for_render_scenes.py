"""product cameras for render scenes

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-08 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import app.core.database


revision: str = '0018'
down_revision: Union[str, None] = '0017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('product_cameras',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('product_model_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('lens_mm', sa.Float(), nullable=True),
    sa.Column('sensor_mm', sa.Float(), nullable=True),
    sa.Column('ortho_scale', sa.Float(), nullable=True),
    sa.Column('location_json', sa.JSON(), nullable=False),
    sa.Column('quaternion_json', sa.JSON(), nullable=False),
    sa.Column('resolution_x', sa.Integer(), nullable=True),
    sa.Column('resolution_y', sa.Integer(), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('created_at', app.core.database.UTCDateTime(), nullable=False),
    sa.Column('updated_at', app.core.database.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['product_model_id'], ['product_models.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('product_model_id', 'name', name='uq_product_camera_name')
    )
    with op.batch_alter_table('product_cameras', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_product_cameras_product_model_id'), ['product_model_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('product_cameras', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_product_cameras_product_model_id'))
    op.drop_table('product_cameras')
