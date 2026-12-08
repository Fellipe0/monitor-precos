"""serpapi keys

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03 18:27:45.490997

As chaves da SerpApi passam a ficar no banco (várias, editadas no app). A SERPAPI_KEY do .env,
se houver, vira a primeira chave, e o uso do mês passa a ser contado nela.
"""
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
import sqlmodel
from alembic import op

from app.config import settings


revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria a tabela serpapi_keys e traz para ela a SERPAPI_KEY do .env, se houver.

    O uso do mês da chave antiga passa a ser contado na chave 1.
    """
    keys = op.create_table('serpapi_keys',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key')
    )
    key = settings.serpapi_key.strip()
    if key:
        op.bulk_insert(keys, [{'id': 1, 'key': key, 'created_at': datetime.now(UTC)}])
        op.execute("UPDATE api_usage SET provider = 'serpapi:1' WHERE provider = 'serpapi'")


def downgrade() -> None:
    """Volta o uso do mês para a chave única e apaga a tabela serpapi_keys."""
    op.execute(
        "UPDATE api_usage SET provider = 'serpapi' "
        "WHERE provider = 'serpapi:' || (SELECT min(id) FROM serpapi_keys)"
    )
    op.drop_table('serpapi_keys')
