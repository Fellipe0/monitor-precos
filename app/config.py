"""Configurações lidas do .env (pydantic-settings) e configuração de logging."""

import logging
import os
import sys
from decimal import Decimal
from logging.handlers import RotatingFileHandler
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = ("127.0.0.1", "localhost")

# App instalado (PyInstaller): a pasta do programa não aceita gravação.
FROZEN = getattr(sys, "frozen", False)


def _user_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "PriceMonitor"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PriceMonitor"
    xdg = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(xdg) / "price-monitor"


# Do código-fonte: data/ e .env na pasta do projeto. Instalado: tudo na pasta do usuário.
DATA_DIR = _user_data_dir() if FROZEN else Path("data")
ENV_FILE = DATA_DIR / ".env" if FROZEN else Path(".env")

# Nativo: o Chromium do Playwright fica dentro do .venv, não no AppData (que o Windows desvia
# para apps empacotados). Instalado: na pasta do usuário, baixado na 1ª vez
# (fetcher.install_browser). O Dockerfile define o caminho dele, então lá nada muda.
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(DATA_DIR / "browsers") if FROZEN else "0")


def _in_container() -> bool:
    # Arquivo criado pelo Docker em todo container; não dá para forjar pelo .env.
    return Path("/.dockerenv").exists()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    app_host: str = "127.0.0.1"
    app_port: int = 8765
    database_url: str = f"sqlite:///{(DATA_DIR / 'monitor.db').as_posix()}"
    data_dir: Path = DATA_DIR
    check_interval_hours: int = 6
    default_alert_threshold_pct: Decimal = Decimal("5")

    # Versões antigas: a migração 0006 traz esta chave para o banco, onde as chaves ficam agora.
    serpapi_key: str = ""
    serpapi_monthly_limit: int = 240  # por chave

    ml_client_id: str = ""
    ml_client_secret: str = ""
    ml_refresh_token: str = ""
    # Nível mínimo de reputação do vendedor no ML (1 a 5; 5 = "5_green"). Lojas oficiais
    # sempre passam.
    ml_min_reputation_level: int = 4

    # App de celular (app/mobile): onde ele está publicado e os relays Nostr públicos que
    # combinam a conexão e guardam a "caixa postal" cifrada. Vários, porque são de terceiros.
    mobile_app_url: str = "https://fellipe0.github.io/monitor-precos/"
    mobile_relays: list[str] = [
        "wss://relay.damus.io",
        "wss://nos.lol",
        "wss://relay.primal.net",
        "wss://relay.snort.social",
    ]
    # Descobre o endereço público do PC para a conexão direta (grátis, sem cadastro).
    mobile_stun_servers: list[str] = ["stun:stun.l.google.com:19302"]

    request_min_delay_seconds: float = 4.0
    match_auto_threshold: float = 0.85
    match_pending_threshold: float = 0.6
    debug: bool = False

    @field_validator("app_host")
    @classmethod
    def _local_only(cls, value: str) -> str:
        if value in LOCAL_HOSTS:
            return value
        # No container o uvicorn precisa ouvir em 0.0.0.0; o docker-compose publica a porta
        # só em 127.0.0.1 do host, então continua inacessível pela rede.
        if value == "0.0.0.0" and _in_container():
            return value
        raise ValueError(
            f"APP_HOST={value!r} não é permitido: o app só aceita conexões do próprio PC. "
            "Use APP_HOST=127.0.0.1 no .env."
        )


settings = Settings()

_logging_ready = False


def setup_logging() -> None:
    """Log em <data_dir>/logs/app.log (rotativo) e no console, quando houver console."""
    global _logging_ready
    if _logging_ready:
        return
    log_dir = settings.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            log_dir / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        )
    ]
    if sys.stderr is not None:  # pythonw (app com janela) não tem console
        handlers.append(logging.StreamHandler())
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if settings.debug else logging.INFO)
    for handler in handlers:
        handler.setFormatter(fmt)
        root.addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _logging_ready = True
