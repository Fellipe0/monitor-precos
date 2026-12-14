"""flight retry

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-14 23:18:17.196443

Busca de voo que veio vazia marca uma nova tentativa (flights.retry_at), uma vez, 2 h depois.
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0015'
down_revision: str | None = '0014'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria a coluna flights.retry_at (nova tentativa depois de busca vazia)."""
    with op.batch_alter_table('flights', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('retry_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True)
        )


def downgrade() -> None:
    """Apaga a coluna flights.retry_at."""
    with op.batch_alter_table('flights', schema=None) as batch_op:
        batch_op.drop_column('retry_at')
