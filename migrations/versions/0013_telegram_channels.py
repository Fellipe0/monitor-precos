"""telegram channels

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 01:15:11.525193

Canais públicos do Telegram onde o app procura promoções dos produtos monitorados.
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

import app.models


revision: str = '0013'
down_revision: str | None = '0012'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria a tabela telegram_channels."""
    op.create_table(
        'telegram_channels',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('title', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('last_message_id', sa.Integer(), nullable=False),
        sa.Column('last_checked_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('last_error', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('offers_found', sa.Integer(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('telegram_channels', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_telegram_channels_name'), ['name'], unique=True)


def downgrade() -> None:
    """Apaga a tabela telegram_channels."""
    op.drop_table('telegram_channels')
