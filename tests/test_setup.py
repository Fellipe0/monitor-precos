"""Config (só localhost), migrations em dia com os modelos, seed idempotente, agendador, aviso."""

from datetime import timedelta
from decimal import Decimal

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from apscheduler.schedulers.background import BackgroundScheduler
from pydantic import ValidationError
from sqlalchemy import text
from sqlmodel import Session, SQLModel, select

from app import config, db, scheduler
from app.models import Store, utcnow
from app.services import notifier
from app.services.notifier import format_message


def test_refuses_to_listen_on_network(monkeypatch):
    monkeypatch.setattr(config, "_in_container", lambda: False)
    with pytest.raises(ValidationError, match="só aceita conexões do próprio PC"):
        config.Settings(_env_file=None, app_host="0.0.0.0")
    assert config.Settings(_env_file=None, app_host="localhost").app_host == "localhost"


def test_container_may_bind_all_interfaces(monkeypatch):
    monkeypatch.setattr(config, "_in_container", lambda: True)
    assert config.Settings(_env_file=None, app_host="0.0.0.0").app_host == "0.0.0.0"
    with pytest.raises(ValidationError):
        config.Settings(_env_file=None, app_host="192.168.0.10")


def test_migrations_match_models(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = db.alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    engine = db.make_engine(url)
    with engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), SQLModel.metadata)
    assert diff == []
    monkeypatch.setattr(db, "engine", engine)
    assert db.is_migrated()


def test_migration_moves_env_key_into_the_app(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = db.alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "0005")
    engine = db.make_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO api_usage (provider, year_month, count) "
                "VALUES ('serpapi', '2026-12', 37)"
            )
        )
    monkeypatch.setattr(config.settings, "serpapi_key", " chave-do-env-0001 ")
    command.upgrade(cfg, "head")
    with engine.connect() as connection:
        keys = connection.execute(text("SELECT id, key FROM serpapi_keys")).all()
        usage = connection.execute(text("SELECT provider, count FROM api_usage")).all()
    assert keys == [(1, "chave-do-env-0001")]
    assert usage == [("serpapi:1", 37)]  # o uso do mês segue com a chave


def test_seed_is_idempotent(engine):
    with Session(engine) as session:
        db.seed_stores(session)
        db.seed_stores(session)
        stores = session.exec(select(Store)).all()
    assert len(stores) == 5
    assert {s.slug: s.adapter for s in stores}["mercadolivre"] == "mercadolivre"


@pytest.fixture
def fresh_scheduler(monkeypatch):
    test_scheduler = BackgroundScheduler()
    monkeypatch.setattr(test_scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "scheduler", test_scheduler)
    return test_scheduler


def test_catch_up_after_pc_was_off(fresh_scheduler):
    scheduler.start()
    ids = {job.id for job in fresh_scheduler.get_jobs()}
    assert "check_all_catchup" in ids  # nunca verificou: roda 1 min após subir
    assert "weekly_catchup" not in ids  # 1ª subida só começa a contar a semana
    assert "weekly_rediscovery" in scheduler.read_state()


def test_no_catch_up_when_recent(fresh_scheduler):
    now = utcnow()
    scheduler._state_file().write_text(
        f'{{"check_all": "{now.isoformat()}", '
        f'"weekly_rediscovery": "{(now - timedelta(days=8)).isoformat()}"}}'
    )
    scheduler.start()
    ids = {job.id for job in fresh_scheduler.get_jobs()}
    assert "check_all_catchup" not in ids
    assert "weekly_catchup" in ids


def test_notification_text():
    title, body = format_message(
        "Mouse G203", "Kabum", Decimal("1299.9"), Decimal("1499.9"), Decimal("13.3")
    )
    assert title == "📉 Mouse G203"
    assert body == "R$ 1.299,90 na Kabum — 13,3% abaixo do valor médio (R$ 1.499,90)"


def test_mac_notification_passes_text_as_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    monkeypatch.setattr(notifier.shutil, "which", lambda name: name)
    monkeypatch.setattr(notifier.subprocess, "run", lambda command, **k: calls.append(command))
    title = 'Mouse" & do shell script "rm -rf ~'
    notifier.show(title, "R$ 10,00")
    assert calls[0][0] == "osascript"
    assert calls[0][-2:] == [title, "R$ 10,00"]  # texto da loja nunca entra no AppleScript
    assert not any(title in part for part in calls[0][:-2])


def test_notification_without_notify_send_only_logs(monkeypatch):
    monkeypatch.setattr(notifier.sys, "platform", "linux")
    monkeypatch.setattr(notifier.shutil, "which", lambda name: None)
    monkeypatch.setattr(notifier.subprocess, "run", lambda *a, **k: pytest.fail("rodou"))
    notifier.show("Price Monitor", "texto")
