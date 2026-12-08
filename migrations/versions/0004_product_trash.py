"""product trash: archived vira paused, trashed_at

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-30 00:30:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0004'
down_revision: str | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# O status é VARCHAR sem CHECK no SQLite: os valores novos não pedem mudar a coluna. Mudar o tipo
# com batch recriaria a tabela products, e o DROP falha com as chaves estrangeiras ligadas.


def upgrade() -> None:
    """Adiciona products.trashed_at e troca o status "archived" por "paused"."""
    op.add_column('products', sa.Column('trashed_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))
    op.execute("UPDATE products SET status = 'paused' WHERE status = 'archived'")


def downgrade() -> None:
    """Volta "paused" e "trashed" para "archived" e remove products.trashed_at."""
    op.execute("UPDATE products SET status = 'archived' WHERE status IN ('paused', 'trashed')")
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.drop_column('trashed_at')
