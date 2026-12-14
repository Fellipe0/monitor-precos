"""flights

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 12:29:28.185615

Aba Voos: o voo monitorado (flights), cada checagem (flight_quotes) e os alertas (flight_alerts).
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
    """Cria as tabelas flights, flight_quotes e flight_alerts."""
    op.create_table('flights',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('origin', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('origin_name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('destination', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('destination_name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('outbound_date', sa.Date(), nullable=False),
    sa.Column('return_date', sa.Date(), nullable=True),
    sa.Column('adults', sa.Integer(), nullable=False),
    sa.Column('children', sa.Integer(), nullable=False),
    sa.Column('infants', sa.Integer(), nullable=False),
    sa.Column('nonstop', sa.Boolean(), nullable=False),
    sa.Column('status', sa.Enum('monitoring', 'paused', 'purchased', 'ended', 'trashed', name='flightstatus'), nullable=False),
    sa.Column('reference_price', app.models.DecimalText(), nullable=True),
    sa.Column('reference_updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('typical_price_low', app.models.DecimalText(), nullable=True),
    sa.Column('typical_price_high', app.models.DecimalText(), nullable=True),
    sa.Column('price_level', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('alert_threshold_pct', app.models.DecimalText(), nullable=False),
    sa.Column('last_price', app.models.DecimalText(), nullable=True),
    sa.Column('last_checked_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('last_error', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('google_flights_url', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('purchased_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('trashed_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('flight_alerts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('flight_id', sa.Integer(), nullable=False),
    sa.Column('price', app.models.DecimalText(), nullable=False),
    sa.Column('reference_price', app.models.DecimalText(), nullable=False),
    sa.Column('summary', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('sent_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['flight_id'], ['flights.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('flight_alerts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_flight_alerts_flight_id'), ['flight_id'], unique=False)

    op.create_table('flight_quotes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('flight_id', sa.Integer(), nullable=False),
    sa.Column('price', app.models.DecimalText(), nullable=False),
    sa.Column('airline', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('summary', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('options', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('price_level', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('captured_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.ForeignKeyConstraint(['flight_id'], ['flights.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('flight_quotes', schema=None) as batch_op:
        batch_op.create_index('ix_flight_quotes_flight_captured', ['flight_id', 'captured_at'], unique=False)



def downgrade() -> None:
    """Apaga as tabelas dos voos."""
    with op.batch_alter_table('flight_quotes', schema=None) as batch_op:
        batch_op.drop_index('ix_flight_quotes_flight_captured')

    op.drop_table('flight_quotes')
    with op.batch_alter_table('flight_alerts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_flight_alerts_flight_id'))

    op.drop_table('flight_alerts')
    op.drop_table('flights')
