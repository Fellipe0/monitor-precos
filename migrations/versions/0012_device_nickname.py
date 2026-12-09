"""device nickname

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-09 14:46:41.463459

Aparelhos: apelido dado no PC, para saber qual é qual (dois "iPhone", por exemplo).
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0012'
down_revision: str | None = '0011'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Acrescenta a coluna nickname (apelido dado no PC) em mobile_devices."""
    with op.batch_alter_table('mobile_devices', schema=None) as batch_op:
        batch_op.add_column(sa.Column('nickname', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    """Tira a coluna nickname de mobile_devices."""
    with op.batch_alter_table('mobile_devices', schema=None) as batch_op:
        batch_op.drop_column('nickname')
