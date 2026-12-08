"""Ambiente do Alembic: usa DATABASE_URL do .env e os modelos de app.models."""

from logging.config import fileConfig

from alembic import context
from sqlmodel import SQLModel

import app.models  # noqa: F401  (registra as tabelas no metadata)
from app.config import settings
from app.db import make_engine

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    """Gera o SQL das migrations sem conectar ao banco (alembic --sql)."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url") or settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Roda as migrations no banco.

    Usa a conexão passada pelo app (config.attributes["connection"]), se houver; senão,
    abre uma com a URL do alembic.ini ou de DATABASE_URL.
    """
    connection = config.attributes.get("connection")
    if connection is None:
        url = config.get_main_option("sqlalchemy.url") or settings.database_url
        with make_engine(url).connect() as connection:
            _run(connection)
    else:
        _run(connection)


def _run(connection) -> None:
    """Roda as migrations numa conexão aberta, em modo batch (SQLite).

    Args:
        connection: Conexão com o banco.
    """
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
