"""joints between separate objects

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-12 18:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0020'
down_revision: Union[str, None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('product_joints', schema=None) as batch_op:
        batch_op.add_column(sa.Column('object_b_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('assembly_json', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('product_joints', schema=None) as batch_op:
        batch_op.drop_column('assembly_json')
        batch_op.drop_column('object_b_id')
