"""Cada teste tem banco SQLite em memória próprio, pasta data/ temporária e nenhuma rede.

Nada da máquina de quem roda entra nos testes: as configurações voltam aos valores padrão
(o .env e as variáveis de ambiente do desenvolvedor são ignorados), conexões e DNS só
funcionam para o próprio PC (127.0.0.1) e o Playwright é trocado por um falso que nunca
abre o Chromium.
"""

import ipaddress
import socket
import sys
import types

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import db
from app.config import Settings, settings
from app.services import updater
from app.sources import fetcher

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


class NetworkBlocked(RuntimeError):
    """Teste tentou sair do PC: simule a resposta (httpx.MockTransport, monkeypatch)."""


def _is_loopback(host) -> bool:
    """Diz se o host é o próprio PC.

    Args:
        host: Host em texto ou bytes; None conta como local (socket sem destino).

    Returns:
        True para localhost, 127.0.0.1, ::1 e outros endereços de loopback.
    """
    if host is None:
        return True
    host = host.decode() if isinstance(host, bytes) else str(host)
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _is_ip_literal(host) -> bool:
    """Diz se o host é um IP escrito direto (não consulta DNS).

    Args:
        host: Host.

    Returns:
        True se o host é um endereço IP.
    """
    try:
        ipaddress.ip_address(str(host).split("%")[0])
        return True
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Bloqueia DNS e conexões para fora de 127.0.0.1 e tira o proxy de quem roda.

    Args:
        monkeypatch: Fixture do pytest para trocar funções.
    """
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *args, **kwargs):
        """Substituto do getaddrinfo que só resolve o próprio PC e IPs escritos direto.

        Args:
            host: Host a resolver.
            *args: Repassados ao getaddrinfo real.
            **kwargs: Repassados ao getaddrinfo real.

        Returns:
            O resultado do getaddrinfo real.

        Raises:
            NetworkBlocked: O host é um nome de site.
        """
        # IP literal não consulta DNS; nome de site consultaria: bloqueado.
        if not (_is_loopback(host) or _is_ip_literal(host)):
            raise NetworkBlocked(f"DNS bloqueado nos testes: {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(sock, address):
        """Substituto do connect que só aceita conexões TCP/IP com o próprio PC.

        Args:
            sock: Socket.
            address: Destino da conexão.

        Returns:
            O resultado do connect real.

        Raises:
            NetworkBlocked: O destino não é o próprio PC.
        """
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address[0]):
            raise NetworkBlocked(f"Conexão bloqueada nos testes: {address}")
        return real_connect(sock, address)

    # Proxy de quem roda (empresa, VPN) também fica de fora: conexão direta, logo bloqueada.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
        monkeypatch.delenv(var.lower(), raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch):
    """Playwright falso: um teste que chegue ao navegador sem simulá-lo falha na hora.

    Args:
        monkeypatch: Fixture do pytest para trocar módulos.
    """

    def sync_playwright():
        """Recusa abrir o navegador real.

        Raises:
            NetworkBlocked: Sempre.
        """
        raise NetworkBlocked("Navegador real nos testes: simule fetcher._fetch_browser")

    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = sync_playwright
    fake.Error = type("Error", (Exception,), {})
    fake.TimeoutError = type("TimeoutError", (fake.Error,), {})
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Configurações nos valores padrão do código, com pasta de dados temporária.

    O .env e as variáveis de ambiente de quem roda não contam. Também zera a espera por
    loja, o cache de DNS do fetcher e o estado da atualização.

    Args:
        tmp_path: Pasta temporária do teste.
        monkeypatch: Fixture do pytest para trocar as configurações.
    """
    # Valores padrão do código, sem ler .env nem variáveis de ambiente de quem roda.
    defaults = Settings.model_construct()
    for name in Settings.model_fields:
        monkeypatch.setattr(settings, name, getattr(defaults, name))
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "database_url", "sqlite://")
    monkeypatch.setattr(settings, "request_min_delay_seconds", 0)
    monkeypatch.setattr(fetcher, "_last_request", {})  # espera por loja não passa de um teste
    fetcher._host_is_public.cache_clear()
    monkeypatch.setattr(updater, "state", updater.State())  # atualização achada não vaza


@pytest.fixture
def engine(monkeypatch):
    """Banco SQLite em memória com as tabelas criadas, no lugar do banco do app.

    Args:
        monkeypatch: Fixture do pytest para trocar o engine.

    Returns:
        O engine do teste.
    """
    test_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(test_engine)
    monkeypatch.setattr(db, "engine", test_engine)
    return test_engine


@pytest.fixture
def session(engine):
    """Sessão no banco do teste, com as lojas aprovadas já criadas.

    Args:
        engine: Engine do teste.

    Yields:
        A sessão.
    """
    with Session(engine) as s:
        db.seed_stores(s)
        yield s


@pytest.fixture
def client(engine, session):
    """Cliente HTTP do app usando o banco do teste.

    Args:
        engine: Engine do teste.
        session: Sessão do teste (garante as lojas criadas).

    Yields:
        O TestClient, em http://127.0.0.1.
    """
    from app.main import app

    def override():
        """Sessão do banco do teste para cada requisição.

        Yields:
            A sessão.
        """
        with Session(engine) as s:
            yield s

    app.dependency_overrides[db.get_session] = override
    yield TestClient(app, base_url="http://127.0.0.1")
    app.dependency_overrides.clear()
