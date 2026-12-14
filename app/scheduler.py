"""Agendador (APScheduler em threads) das tarefas periódicas.

Verificação a cada N horas, redescoberta semanal, voos de hora em hora (cada voo é checado
uma vez por dia) e limpeza diária da lixeira; no app instalado, procura versão nova.

A última execução fica em data/scheduler_state.json para recuperar o atraso quando o PC
passou um tempo desligado.
"""

import json
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from app import db
from app.config import FROZEN, settings
from app.models import utcnow
from app.services import flights, monitor, products, updater

log = logging.getLogger(__name__)

WEEK = timedelta(days=7)

scheduler = BackgroundScheduler(
    job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 3600}
)


def _state_file():
    """Arquivo com a última execução de cada tarefa.

    Returns:
        O caminho de scheduler_state.json na pasta de dados.
    """
    return settings.data_dir / "scheduler_state.json"


def read_state() -> dict[str, datetime]:
    """Lê a última execução de cada tarefa.

    Returns:
        {tarefa: momento}; vazio se o arquivo não existe ou está corrompido.
    """
    try:
        raw = json.loads(_state_file().read_text(encoding="utf-8"))
        return {key: datetime.fromisoformat(value) for key, value in raw.items()}
    except (FileNotFoundError, ValueError):
        return {}


def _save(key: str) -> None:
    """Grava agora como a última execução da tarefa.

    Args:
        key: Nome da tarefa.
    """
    state = read_state()
    state[key] = utcnow()
    _state_file().parent.mkdir(parents=True, exist_ok=True)
    _state_file().write_text(
        json.dumps({k: v.isoformat() for k, v in state.items()}), encoding="utf-8"
    )


def _using_main_pc() -> bool:
    """Este PC usa outro como principal: quem monitora é o principal, não este."""
    from app.mobile import link

    if link.service.active:
        log.info("Este PC usa outro como principal: verificação local pulada")
        return True
    return False


def run_check_all() -> None:
    """Tarefa: verifica os preços de todos os produtos monitorados."""
    if _using_main_pc():
        return
    log.info("Verificação geral iniciada")
    monitor.check_all()
    _save("check_all")
    log.info("Verificação geral concluída")


def run_weekly_rediscovery() -> None:
    """Tarefa: refaz a busca em outras lojas de todos os produtos."""
    if _using_main_pc():
        return
    log.info("Redescoberta semanal iniciada")
    monitor.weekly_rediscovery()
    _save("weekly_rediscovery")
    log.info("Redescoberta semanal concluída")


def run_check_flights() -> None:
    """Tarefa: checa os voos que passaram de 1 dia sem checagem."""
    if _using_main_pc():
        return
    if checked := flights.check_due():
        log.info("Voos checados: %d", checked)


def run_purge_trash() -> None:
    """Tarefa: apaga de vez o que está na lixeira há 30 dias (produtos e voos)."""
    with db.new_session() as session:
        products.purge_expired(session)
        flights.purge_expired(session)


def last_check() -> datetime | None:
    """Momento da última verificação geral.

    Returns:
        O momento, ou None se nunca rodou.
    """
    return read_state().get("check_all")


def start() -> None:
    """Agenda as tarefas e liga o agendador.

    Se o PC ficou desligado e passou da hora, agenda a verificação para 1 minuto depois e
    a redescoberta para 5 minutos depois.
    """
    interval = timedelta(hours=settings.check_interval_hours)
    scheduler.add_job(run_check_all, "interval", hours=settings.check_interval_hours,
                      id="check_all", replace_existing=True)  # fmt: skip
    scheduler.add_job(run_weekly_rediscovery, "interval", weeks=1,
                      id="weekly_rediscovery", replace_existing=True)  # fmt: skip
    # Voos: de hora em hora vê quais passaram de 1 dia sem checagem. Começa 2 minutos depois de
    # abrir, para não disputar com a abertura do app.
    scheduler.add_job(run_check_flights, "interval", hours=1,
                      next_run_time=utcnow() + timedelta(minutes=2),
                      id="check_flights", replace_existing=True)  # fmt: skip
    # Lixeira: apaga o que passou de 30 dias, ao abrir o app e depois uma vez por dia.
    scheduler.add_job(run_purge_trash, "interval", days=1, next_run_time=utcnow(),
                      id="purge_trash", replace_existing=True)  # fmt: skip
    # Versão nova (tag publicada no GitHub): procura ao abrir e a cada 30 minutos. Do
    # código-fonte não procura, porque lá se atualiza com git pull.
    if FROZEN:
        scheduler.add_job(updater.check, "interval", minutes=30, next_run_time=utcnow(),
                          id="update_check", replace_existing=True)  # fmt: skip

    # Recuperação: PC estava desligado e passou da hora.
    now, state = utcnow(), read_state()
    if now - state.get("check_all", datetime.min.replace(tzinfo=now.tzinfo)) > interval:
        scheduler.add_job(run_check_all, "date", run_date=now + timedelta(minutes=1),
                          id="check_all_catchup", replace_existing=True)  # fmt: skip
    if "weekly_rediscovery" not in state:
        _save("weekly_rediscovery")  # 1ª subida: começa a contar a semana (o cadastro já buscou)
    elif now - state["weekly_rediscovery"] > WEEK:
        scheduler.add_job(run_weekly_rediscovery, "date", run_date=now + timedelta(minutes=5),
                          id="weekly_catchup", replace_existing=True)  # fmt: skip
    scheduler.start()
    log.info("Agendador ativo: verificação a cada %sh", settings.check_interval_hours)


def shutdown() -> None:
    """Desliga o agendador sem esperar as tarefas em andamento."""
    if scheduler.running:
        scheduler.shutdown(wait=False)
