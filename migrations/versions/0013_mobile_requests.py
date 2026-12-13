"""mobile requests

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 04:34:59.667866

Cadastro no celular com o PC desligado: a resposta de cada pedido fica guardada, para o
mesmo pedido chegando de novo não ser cadastrado duas vezes.
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0013'
down_revision: str | None = '0012'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria a tabela mobile_requests (pedidos do celular e as respostas dadas)."""
    op.create_table(
        'mobile_requests',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('device_id', sa.Integer(), nullable=False),
        sa.Column('req', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('answer', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('device_id', 'req'),
    )
    with op.batch_alter_table('mobile_requests', schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f('ix_mobile_requests_device_id'), ['device_id'], unique=False
        )


def downgrade() -> None:
    """Apaga a tabela mobile_requests."""
    op.drop_table('mobile_requests')
