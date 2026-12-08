"""Banco SQLite: engine (WAL), sessões, checagem de migrations e seed das lojas."""

import logging
from collections.abc import Iterator
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url
from sqlmodel import Session, create_engine, select

from app.config import settings
from app.models import Store

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent

STORES = [
    ("amazon", "Amazon", "amazon.com.br", "amazon"),  # sem schema.org: app/sources/stores
    ("mercadolivre", "Mercado Livre", "mercadolivre.com.br", "mercadolivre"),
    # Magalu e Casas Bahia bloqueiam leitura automática (HTTP 403, 2026-11): preço do Google.
    ("magalu", "Magalu", "magazineluiza.com.br", "google_shopping"),
    ("kabum", "Kabum", "kabum.com.br", "generic_jsonld"),
    ("casasbahia", "Casas Bahia", "casasbahia.com.br", "google_shopping"),
]


def make_engine(url: str) -> Engine:
    """Cria o engine do banco, com a pasta do arquivo criada se faltar.

    Cada conexão liga o modo WAL e as chaves estrangeiras.

    Args:
        url: URL do banco (SQLAlchemy).

    Returns:
        O engine pronto para uso em várias threads.
    """
    database = make_url(url).database
    if database and database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)
    new_engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(new_engine, "connect")
    def _pragmas(dbapi_connection, _record):
        """Liga WAL e chaves estrangeiras em cada conexão nova.

        Args:
            dbapi_connection: Conexão sqlite3 recém-aberta.
            _record: Registro do pool (não usado).
        """
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return new_engine


engine = make_engine(settings.database_url)


def get_session() -> Iterator[Session]:
    """Dependência do FastAPI: uma sessão por requisição.

    Yields:
        Sessão do banco, fechada ao fim da requisição.
    """
    with Session(engine) as session:
        yield session


def new_session() -> Session:
    """Abre uma sessão para jobs em segundo plano.

    Lê `engine` na hora da chamada, para os testes poderem trocá-lo.

    Returns:
        Sessão nova; quem chama fecha (use com `with`).
    """
    return Session(engine)


def alembic_config() -> Config:
    """Configuração do Alembic do projeto.

    Returns:
        A configuração lida de alembic.ini.
    """
    return Config(str(ROOT / "alembic.ini"))


def is_migrated() -> bool:
    """Diz se o banco está na última migration.

    Returns:
        True se a revisão do banco é a head do Alembic.
    """
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    return current == head


def seed_stores(session: Session) -> None:
    """Cria as lojas aprovadas; rodar de novo não duplica nem mexe em `enabled`.

    O `adapter` é do código (qual leitor usar), então acompanha a lista STORES.

    Args:
        session: Sessão do banco.
    """
    existing = {s.slug: s for s in session.exec(select(Store)).all()}
    for slug, name, domain, adapter in STORES:
        store = existing.get(slug)
        if store is None:
            session.add(Store(slug=slug, name=name, domain=domain, adapter=adapter))
        elif store.adapter != adapter:
            store.adapter = adapter
            session.add(store)
    session.commit()
