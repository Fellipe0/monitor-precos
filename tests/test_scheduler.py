"""Jobs do agendador e o arquivo com a última execução."""

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from sqlmodel import Session

from app import scheduler
from app.models import Product, ProductStatus
from helpers import make_product


def test_state_file_missing_or_corrupt_is_empty():
    """Arquivo de estado ausente ou corrompido conta como nenhuma execução."""
    assert scheduler.read_state() == {}
    scheduler._state_file().write_text("{não é json", encoding="utf-8")
    assert scheduler.read_state() == {}
    assert scheduler.last_check() is None


def test_check_all_job_runs_monitor_and_records_time(monkeypatch):
    """A tarefa de verificação roda o monitor e grava a hora."""
    calls = []
    monkeypatch.setattr(scheduler.monitor, "check_all", lambda: calls.append("check"))
    scheduler.run_check_all()
    assert calls == ["check"]
    assert scheduler.last_check() is not None


def test_weekly_rediscovery_job_records_time(monkeypatch):
    """A tarefa de redescoberta semanal grava a hora."""
    calls = []
    monkeypatch.setattr(scheduler.monitor, "weekly_rediscovery", lambda: calls.append("weekly"))
    scheduler.run_weekly_rediscovery()
    assert calls == ["weekly"]
    assert "weekly_rediscovery" in scheduler.read_state()


def test_purge_trash_job_uses_its_own_session(session):
    """A limpeza da lixeira abre a própria sessão e apaga o que venceu."""
    from datetime import timedelta

    from app.models import utcnow

    trashed = ProductStatus.trashed
    old = make_product(session, status=trashed, trashed_at=utcnow() - timedelta(days=31))
    kept = make_product(session, status=trashed, trashed_at=utcnow() - timedelta(days=2))
    old_id, kept_id = old.id, kept.id
    scheduler.run_purge_trash()
    session.expire_all()
    assert session.get(Product, old_id) is None
    assert session.get(Product, kept_id) is not None


def test_start_registers_recurring_jobs_and_shutdown(monkeypatch):
    """Ao ligar, o agendador registra as tarefas periódicas; depois desliga."""
    test_scheduler = BackgroundScheduler()
    monkeypatch.setattr(scheduler, "scheduler", test_scheduler)
    scheduler.start()
    try:
        ids = {job.id for job in test_scheduler.get_jobs()}
        assert {"check_all", "weekly_rediscovery", "purge_trash"} <= ids
        assert test_scheduler.running
    finally:
        test_scheduler.remove_all_jobs()  # nada roda de verdade
        scheduler.shutdown()
    assert not test_scheduler.running
    scheduler.shutdown()  # parado: não faz nada


def test_installed_app_looks_for_new_version_on_start_and_every_half_hour(monkeypatch):
    """Só o app instalado procura versão nova, ao abrir e a cada 30 minutos."""
    test_scheduler = BackgroundScheduler()
    monkeypatch.setattr(scheduler, "scheduler", test_scheduler)
    scheduler.start()  # código-fonte: atualiza com git pull, não consulta o GitHub
    try:
        assert test_scheduler.get_job("update_check") is None
    finally:
        test_scheduler.remove_all_jobs()
        scheduler.shutdown()

    test_scheduler = BackgroundScheduler()
    monkeypatch.setattr(scheduler, "scheduler", test_scheduler)
    monkeypatch.setattr(scheduler, "FROZEN", True)
    scheduler.start()
    try:
        job = test_scheduler.get_job("update_check")
        assert job.func is scheduler.updater.check
        assert job.trigger.interval.total_seconds() == 30 * 60  # versão nova sem reabrir o app
        assert job.next_run_time is not None  # já ao abrir o app
    finally:
        test_scheduler.remove_all_jobs()
        scheduler.shutdown()


def test_flights_job_checks_every_hour_from_two_minutes_after_opening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Os voos têm tarefa própria: de hora em hora, a partir de 2 minutos depois de abrir."""
    test_scheduler = BackgroundScheduler()
    monkeypatch.setattr(scheduler, "scheduler", test_scheduler)
    scheduler.start()
    try:
        job = test_scheduler.get_job("check_flights")
        assert job.func is scheduler.run_check_flights
        assert job.trigger.interval.total_seconds() == 3600
        assert job.next_run_time is not None
    finally:
        test_scheduler.remove_all_jobs()
        scheduler.shutdown()


def test_flights_job_runs_the_daily_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tarefa dos voos chama a checagem dos que estão na hora."""
    calls = []
    monkeypatch.setattr(scheduler.flights, "check_due", lambda: calls.append("voos") or 0)
    scheduler.run_check_flights()
    assert calls == ["voos"]


def test_flights_job_is_skipped_when_this_pc_uses_another(monkeypatch: pytest.MonkeyPatch) -> None:
    """Este PC usando outro como principal: quem checa os voos é o principal."""
    calls = []
    monkeypatch.setattr(scheduler, "_using_main_pc", lambda: True)
    monkeypatch.setattr(scheduler.flights, "check_due", lambda: calls.append("voos") or 0)
    scheduler.run_check_flights()
    assert calls == []


def test_purge_trash_also_removes_old_flights(session: Session) -> None:
    """A limpeza da lixeira também apaga os voos vencidos."""
    from datetime import timedelta

    from app.models import Flight, FlightStatus, utcnow
    from helpers import make_flight

    old = make_flight(
        session, status=FlightStatus.trashed, trashed_at=utcnow() - timedelta(days=31)
    )
    old_id = old.id
    scheduler.run_purge_trash()
    session.expire_all()
    assert session.get(Flight, old_id) is None
