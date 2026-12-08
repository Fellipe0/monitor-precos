"""product allow packs

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-03 21:30:00

Trava "Aceitar packs" do produto: ligada (padrão), oferta em pack/kit conta pelo preço por
unidade; desligada, só a mesma quantidade do produto.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0009'
down_revision: str | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Adiciona products.allow_packs ("Aceitar packs"), ligado nos produtos que já existem."""
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.add_column(sa.Column('allow_packs', sa.Boolean(), server_default='1', nullable=False))


def downgrade() -> None:
    """Remove products.allow_packs."""
    # DROP COLUMN direto: com batch a tabela products seria recriada, e o DROP falha com as
    # chaves estrangeiras ligadas (ver 0004).
    op.execute("ALTER TABLE products DROP COLUMN allow_packs")
