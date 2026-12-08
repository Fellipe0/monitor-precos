"""product typical prices

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-29 23:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.models


revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Adiciona a faixa "O preço normalmente é de X–Y" do Google aos produtos."""
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.add_column(sa.Column('typical_price_low', app.models.DecimalText(), nullable=True))
        batch_op.add_column(sa.Column('typical_price_high', app.models.DecimalText(), nullable=True))


def downgrade() -> None:
    """Remove a faixa de preço do Google dos produtos."""
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.drop_column('typical_price_high')
        batch_op.drop_column('typical_price_low')
