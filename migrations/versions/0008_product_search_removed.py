"""product search removed terms

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-03 20:30:00

A busca volta a ser sempre a automática pelos links; o produto guarda só os termos que a pessoa
tirou (um por linha). A busca editada inteira (search_terms) sai.
"""
from collections.abc import Sequence

from alembic import op


revision: str = '0008'
down_revision: str | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# RENAME COLUMN direto no SQLite: com batch a tabela products seria recriada, e o DROP falha com
# as chaves estrangeiras ligadas (ver 0004). A busca editada não vira termos tirados: começa vazio.


def upgrade() -> None:
    """Troca a busca editada (search_terms) pelos termos tirados (search_removed), vazios."""
    op.execute("ALTER TABLE products RENAME COLUMN search_terms TO search_removed")
    op.execute("UPDATE products SET search_removed = NULL")


def downgrade() -> None:
    """Volta search_removed para search_terms, vazio."""
    op.execute("ALTER TABLE products RENAME COLUMN search_removed TO search_terms")
    op.execute("UPDATE products SET search_terms = NULL")
