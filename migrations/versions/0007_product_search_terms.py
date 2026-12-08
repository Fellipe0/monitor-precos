"""product search terms

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03 18:57:26.487090

Termos da busca editados pela pessoa na página do produto (uma busca por linha).
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Adiciona products.search_terms (busca editada pela pessoa)."""
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.add_column(sa.Column('search_terms', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    """Remove products.search_terms."""
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.drop_column('search_terms')
