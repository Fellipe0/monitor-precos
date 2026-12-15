"""Os testes não dependem da máquina de quem roda: sem rede, sem .env, sem navegador real."""

import socket

import httpx
import pytest
from conftest import NetworkBlocked

from app.config import Settings, settings


def test_settings_are_code_defaults_with_temporary_data_dir(tmp_path):
    """Configurações nos testes são as padrão do código, com pasta de dados temporária."""
    defaults = Settings.model_construct()
    assert settings.data_dir == tmp_path
    assert settings.database_url == "sqlite://"  # nunca o monitor.db de verdade
    assert settings.serpapi_key == "" and settings.ml_refresh_token == ""
    assert settings.check_interval_hours == defaults.check_interval_hours
    assert settings.app_port == defaults.app_port


def test_dns_for_websites_is_blocked():
    """Consulta de DNS para site de verdade falha com NetworkBlocked."""
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("www.kabum.com.br", 443)


def test_connection_outside_the_pc_is_blocked():
    """Conexão para fora do PC falha com NetworkBlocked."""
    with pytest.raises(NetworkBlocked):
        httpx.get("https://8.8.8.8/", timeout=1)


def test_loopback_still_works():
    """Conexões com o próprio PC continuam funcionando."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with socket.create_connection(server.getsockname(), timeout=1):
            pass


def test_real_browser_is_never_launched():
    """O Playwright dos testes nunca abre o Chromium de verdade."""
    from playwright.sync_api import sync_playwright

    with pytest.raises(NetworkBlocked):
        sync_playwright()


def test_offers_made_in_the_same_instant_get_different_links(session, monkeypatch):
    """Duas ofertas da mesma loja criadas no mesmo instante (relógio do Windows) não colidem."""
    import helpers
    from app.models import utcnow

    frozen = utcnow()
    monkeypatch.setattr(helpers, "utcnow", lambda: frozen)
    product = helpers.make_product(session)
    first = helpers.make_offer(session, product, "amazon")
    second = helpers.make_offer(session, product, "amazon")
    assert first.url != second.url
