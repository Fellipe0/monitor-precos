"""device kind

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-08 02:00:00

Aparelhos: celular ou outro PC usando este como principal.
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0011'
down_revision: str | None = '0010'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Acrescenta a coluna kind em mobile_devices; os aparelhos que já existem são celulares."""
    with op.batch_alter_table('mobile_devices', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False,
                server_default='phone',
            )
        )


def downgrade() -> None:
    """Tira a coluna kind de mobile_devices."""
    with op.batch_alter_table('mobile_devices', schema=None) as batch_op:
        batch_op.drop_column('kind')
