"""Cada teste tem banco SQLite em memória próprio, pasta data/ temporária e nenhuma rede."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import db
from app.config import settings
from app.sources import fetcher


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "request_min_delay_seconds", 0)
    monkeypatch.setattr(settings, "serpapi_key", "")
    monkeypatch.setattr(settings, "ml_client_id", "")
    monkeypatch.setattr(settings, "ml_client_secret", "")
    monkeypatch.setattr(settings, "ml_refresh_token", "")
    monkeypatch.setattr(settings, "debug", False)
    fetcher._host_is_public.cache_clear()


@pytest.fixture
def engine(monkeypatch):
    test_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(test_engine)
    monkeypatch.setattr(db, "engine", test_engine)
    return test_engine


@pytest.fixture
def session(engine):
    with Session(engine) as s:
        db.seed_stores(s)
        yield s


@pytest.fixture
def client(engine, session):
    from app.main import app

    def override():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[db.get_session] = override
    yield TestClient(app, base_url="http://127.0.0.1")
    app.dependency_overrides.clear()
