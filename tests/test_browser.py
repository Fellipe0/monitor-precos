"""Navegador do app: abre uma página no Chromium e guarda as respostas JSON que interessam.

O Playwright é sempre falso aqui; o Chromium real nunca abre.
"""

import socket
import sys
import types

import pytest

from app.sources import browser
from app.sources.fetcher import BlockedError, FetchError, InvalidUrlError

PUBLIC_IP = "93.184.216.34"
API = "https://api.loja.com.br/ofertas/"


@pytest.fixture
def public_dns(monkeypatch):
    """DNS falso: localhost é o PC; qualquer outro host, IP público.

    Args:
        monkeypatch: Fixture do pytest para trocar socket.getaddrinfo.
    """

    def getaddrinfo(host, port, *args, **kwargs):
        """Resolve localhost para o PC e o resto para um IP público.

        Args:
            host: Host a resolver.
            port: Porta.
            *args: Ignorados.
            **kwargs: Ignorados.

        Returns:
            Um endereço IPv4 TCP.
        """
        ip = "127.0.0.1" if host in ("localhost", "127.0.0.1") else PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def fake_chromium(monkeypatch, *, responses=(), late=(), final_url="https://www.loja.com.br/busca",
                  status=200, goto_error=None):  # fmt: skip
    """Playwright falso: a página "recebe" as respostas dadas e um relógio falso anda.

    Args:
        monkeypatch: Fixture do pytest para trocar o módulo e o relógio.
        responses: (url, json) que chegam logo ao abrir a página.
        late: (segundo, url, json) que chegam depois, no segundo dado do relógio falso.
        final_url: Endereço onde a página termina.
        status: Status HTTP da página.
        goto_error: Mensagem de erro ao abrir a página, se houver.

    Returns:
        Registro com o contexto, as rotas, o endereço aberto, quanto esperou e se fechou.
    """
    log = {"routes": [], "closed": False, "waited": 0.0}
    clock = {"now": 0.0}
    Error = type("Error", (Exception,), {})
    pending = sorted(late)

    def response(url, body):
        """Resposta falsa do Playwright.

        Args:
            url: Endereço da resposta.
            body: JSON da resposta, ou uma exceção para json() lançar.

        Returns:
            Objeto com url e json().
        """

        def json():
            """Corpo da resposta.

            Returns:
                O JSON dado.

            Raises:
                Exception: Quando o corpo dado é uma exceção.
            """
            if isinstance(body, Exception):
                raise body
            return body

        return types.SimpleNamespace(url=url, json=json)

    class Page:
        """Página falsa.

        Attributes:
            url: Endereço final da página.
        """

        url = final_url

        def __init__(self):
            """Começa sem ouvintes."""
            self.listeners = []

        def route(self, pattern, handler):
            """Registra o interceptador de requisições.

            Args:
                pattern: Padrão dos endereços.
                handler: Interceptador.
            """
            log["routes"].append(handler)

        def on(self, event, handler):
            """Registra o ouvinte de respostas.

            Args:
                event: Nome do evento.
                handler: Ouvinte.
            """
            assert event == "response"
            self.listeners.append(handler)

        def emit(self, url, body):
            """Entrega uma resposta aos ouvintes.

            Args:
                url: Endereço da resposta.
                body: JSON da resposta.
            """
            for handler in self.listeners:
                handler(response(url, body))

        def goto(self, url, **kwargs):
            """Abre a página e entrega as primeiras respostas.

            Args:
                url: Endereço.
                **kwargs: Ignorados.

            Returns:
                Resposta com o status configurado.

            Raises:
                Error: Quando o teste pediu erro ao abrir.
            """
            if goto_error:
                raise Error(goto_error)
            log["goto"] = url
            for item in responses:
                self.emit(*item)
            return types.SimpleNamespace(status=status)

        def wait_for_timeout(self, ms):
            """Faz o relógio falso andar e entrega as respostas que chegam nesse tempo.

            Args:
                ms: Milissegundos.
            """
            clock["now"] += ms / 1000
            log["waited"] = clock["now"]
            while pending and pending[0][0] <= clock["now"]:
                self.emit(*pending.pop(0)[1:])

        def content(self):
            """HTML da página.

            Returns:
                Uma página mínima.
            """
            return "<html><title>Busca</title></html>"

    class Browser:
        """Navegador falso."""

        def new_context(self, **kwargs):
            """Registra as opções do contexto.

            Args:
                **kwargs: Opções do contexto.

            Returns:
                Contexto que cria páginas falsas.
            """
            log["context"] = kwargs
            return types.SimpleNamespace(new_page=Page)

        def close(self):
            """Registra que o navegador fechou."""
            log["closed"] = True

    class PW:
        """Playwright falso, usado com `with`.

        Attributes:
            chromium: Abre o navegador falso.
        """

        chromium = types.SimpleNamespace(launch=lambda headless: log.update(headless=headless)
                                         or Browser())  # fmt: skip

        def __enter__(self):
            """Entra no `with`.

            Returns:
                O próprio objeto.
            """
            return self

        def __exit__(self, *exc):
            """Sai do `with` sem engolir exceções.

            Args:
                *exc: Exceção em andamento, se houver.

            Returns:
                False.
            """
            return False

    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = PW
    module.Error = Error
    module.TimeoutError = type("TimeoutError", (Error,), {})
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    monkeypatch.setattr(browser.time, "monotonic", lambda: clock["now"])
    return log


def wanted(url: str) -> bool:
    """Diz se a resposta é da API de ofertas da loja de teste.

    Args:
        url: Endereço da resposta.

    Returns:
        True para a API de ofertas.
    """
    return url.startswith(API)


def test_visit_keeps_only_the_wanted_json_and_closes_the_browser(public_dns, monkeypatch):
    """A visita guarda só as respostas pedidas, em português do Brasil, sem janela, e fecha."""
    log = fake_chromium(monkeypatch, responses=[
        ("https://www.loja.com.br/analytics", {"x": 1}),
        (API + "azul", {"offers": [1]}),
    ])  # fmt: skip
    page = browser.visit("https://www.loja.com.br/busca", wanted)
    assert page.responses == [(API + "azul", {"offers": [1]})]
    assert page.status == 200 and page.final_url == "https://www.loja.com.br/busca"
    assert "Busca" in page.html
    assert log["headless"] is True and log["closed"]
    assert log["context"]["locale"] == "pt-BR"
    assert log["context"]["timezone_id"] == "America/Sao_Paulo"
    assert "user_agent" not in log["context"]  # o navegador se apresenta como é


def test_visit_waits_for_the_answers_that_arrive_later(public_dns, monkeypatch):
    """A visita espera as respostas que chegam aos poucos e para quando elas param."""
    log = fake_chromium(monkeypatch, late=[
        (3, API + "azul", {"n": 1}),
        (5, API + "gol", {"n": 2}),
    ])  # fmt: skip
    page = browser.visit("https://www.loja.com.br/busca", wanted, quiet_seconds=4)
    assert [url for url, _ in page.responses] == [API + "azul", API + "gol"]
    assert 9 <= log["waited"] < 10  # a última chegou no 5º segundo; mais 4 de silêncio


def test_visit_gives_up_waiting_at_the_time_limit(public_dns, monkeypatch):
    """Sem nenhuma resposta pedida, a visita desiste no tempo máximo e devolve a página."""
    log = fake_chromium(monkeypatch)
    page = browser.visit("https://www.loja.com.br/busca", wanted, timeout_seconds=20)
    assert page.responses == []
    assert 20 <= log["waited"] < 21 and log["closed"]


def test_visit_skips_an_answer_that_is_not_json(public_dns, monkeypatch):
    """Resposta pedida que não é JSON fica de fora, sem derrubar a visita."""
    fake_chromium(monkeypatch, responses=[
        (API + "azul", ValueError("não é JSON")),
        (API + "gol", {"ok": True}),
    ])  # fmt: skip
    page = browser.visit("https://www.loja.com.br/busca", wanted)
    assert page.responses == [(API + "gol", {"ok": True})]


def test_visit_refuses_internal_address_before_opening(public_dns, monkeypatch):
    """Endereço do PC ou da rede local é recusado antes de abrir o navegador."""
    log = fake_chromium(monkeypatch)
    with pytest.raises(InvalidUrlError):
        browser.visit("http://127.0.0.1:8765/", wanted)
    assert "headless" not in log


def test_visit_refuses_a_page_that_ends_on_an_internal_address(public_dns, monkeypatch):
    """Página que termina num endereço interno é recusada."""
    fake_chromium(monkeypatch, final_url="http://127.0.0.1/admin")
    with pytest.raises(InvalidUrlError):
        browser.visit("https://www.loja.com.br/busca", wanted)


def test_visit_guard_blocks_requests_to_internal_addresses(public_dns, monkeypatch):
    """Durante a visita, requisições para endereços internos são barradas."""
    log = fake_chromium(monkeypatch)
    browser.visit("https://www.loja.com.br/busca", wanted)
    calls = []

    def route(url):
        """Rota falsa do Playwright que registra a decisão.

        Args:
            url: Endereço da requisição interceptada.

        Returns:
            Objeto com a requisição, abort e continue_.
        """
        return types.SimpleNamespace(
            request=types.SimpleNamespace(url=url),
            abort=lambda: calls.append(("abort", url)),
            continue_=lambda: calls.append(("continue", url)),
        )

    log["routes"][0](route("http://127.0.0.1:8765/"))
    log["routes"][0](route(API + "azul"))
    assert calls == [("abort", "http://127.0.0.1:8765/"), ("continue", API + "azul")]


def test_visit_reports_a_browser_failure(public_dns, monkeypatch):
    """Falha do navegador ao abrir a página vira FetchError, e o navegador fecha."""
    log = fake_chromium(monkeypatch, goto_error="net::ERR_NAME_NOT_RESOLVED")
    with pytest.raises(FetchError, match="ERR_NAME_NOT_RESOLVED"):
        browser.visit("https://www.loja.com.br/busca", wanted)
    assert log["closed"]


def test_visit_without_playwright_says_the_browser_is_missing(public_dns, monkeypatch):
    """Sem o Playwright instalado, a visita avisa que falta o navegador."""
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(BlockedError, match="navegador"):
        browser.visit("https://www.loja.com.br/busca", wanted)
