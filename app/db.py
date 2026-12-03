"""Engine do SQLite (WAL), sessão para o FastAPI, checagem de migrations e seed das lojas."""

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
    database = make_url(url).database
    if database and database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)
    new_engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(new_engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return new_engine


engine = make_engine(settings.database_url)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def new_session() -> Session:
    """Sessão para jobs em segundo plano (lê `engine` na hora, para os testes trocarem)."""
    return Session(engine)


def alembic_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


def is_migrated() -> bool:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    return current == head


def seed_stores(session: Session) -> None:
    """Cria as lojas aprovadas; rodar de novo não duplica nem mexe em `enabled`.

    O `adapter` é do código (qual leitor usar), então acompanha a lista acima.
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
