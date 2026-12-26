"""file filament slots and hidden placeholder filaments

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-12 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0019'
down_revision: Union[str, None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('filaments', schema=None) as batch_op:
        batch_op.add_column(sa.Column('is_hidden', sa.Boolean(), server_default='0', nullable=False))
    with op.batch_alter_table('product_models', schema=None) as batch_op:
        batch_op.add_column(sa.Column('file_filaments_json', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('slot_placeholders_json', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('product_models', schema=None) as batch_op:
        batch_op.drop_column('slot_placeholders_json')
        batch_op.drop_column('file_filaments_json')
    with op.batch_alter_table('filaments', schema=None) as batch_op:
        batch_op.drop_column('is_hidden')
