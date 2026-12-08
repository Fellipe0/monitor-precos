"""mobile devices

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-06 18:00:00

App de celular: as chaves do PC (identidade Nostr e VAPID) e os celulares pareados.
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0010'
down_revision: str | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Cria as tabelas do app de celular: mobile_identity e mobile_devices."""
    op.create_table(
        'mobile_identity',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nostr_secret', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('vapid_private', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'mobile_devices',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('secret', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('pubkey', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('push_subscription', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('expires_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('paired_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('last_seen_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('secret'),
    )
    with op.batch_alter_table('mobile_devices', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_mobile_devices_pubkey'), ['pubkey'], unique=False)


def downgrade() -> None:
    """Apaga as tabelas do app de celular."""
    op.drop_table('mobile_devices')
    op.drop_table('mobile_identity')
