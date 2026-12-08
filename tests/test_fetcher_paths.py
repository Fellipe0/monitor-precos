"""Caminhos do fetcher que tocam o mundo de fora, todos simulados.

httpx, Chromium e o download do navegador.
"""

import socket
import subprocess
import sys
import types

import httpx
import pytest

from app.sources import fetcher
from app.sources.fetcher import BlockedError, FetchError, FetchResult, InvalidUrlError
from helpers import html

PUBLIC_IP = "93.184.216.34"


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


def mock_http(monkeypatch, handler):
    """Faz todo cliente httpx do fetcher responder com o `handler` dado.

    Args:
        monkeypatch: Fixture do pytest para trocar httpx.Client.
        handler: Função que recebe a requisição e devolve a resposta.
    """
    real_client = httpx.Client

    def client(**kwargs):
        """Cliente httpx com transporte simulado.

        Args:
            **kwargs: Repassados ao httpx.Client real.

        Returns:
            O cliente.
        """
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(fetcher.httpx, "Client", client)


def test_unresolvable_host_is_invalid(monkeypatch):
    """Host que não resolve é link inválido."""

    def fail(*a, **k):
        """Simula o DNS sem resposta.

        Args:
            *a: Ignorados.
            **k: Ignorados.

        Raises:
            socket.gaierror: Sempre.
        """
        raise socket.gaierror("sem nome")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(InvalidUrlError, match="resolver"):
        fetcher.validate_url("https://nao-existe.invalid/")


def test_invalid_port_is_rejected():
    """Porta inválida no link é recusada."""
    with pytest.raises(InvalidUrlError, match="Porta"):
        fetcher.validate_url("https://8.8.8.8:99999/")


def test_http_page_with_product_data_skips_browser(public_dns, monkeypatch):
    """Página com dados de produto no httpx não abre o navegador."""
    seen = []

    def handler(request):
        """Guarda o User-Agent e devolve uma página de produto.

        Args:
            request: Requisição feita.

        Returns:
            Resposta 200 com a página.
        """
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, text=html("multi_offer_pix.html"))

    mock_http(monkeypatch, handler)
    monkeypatch.setattr(fetcher, "_fetch_browser", lambda u: pytest.fail("abriu navegador"))
    result = fetcher.fetch("https://www.kabum.com.br/produto/1")
    assert result.status == 200 and not result.used_browser
    assert seen == [fetcher.USER_AGENT]


def test_http_redirect_to_internal_address_is_refused(public_dns, monkeypatch):
    """Redirecionamento HTTP para endereço interno é recusado."""

    def handler(request):
        """Redireciona a loja para o PC; seguir o redirecionamento falha o teste.

        Args:
            request: Requisição feita.

        Returns:
            Redirecionamento 302 para 127.0.0.1.
        """
        if request.url.host == "www.kabum.com.br":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        return pytest.fail("seguiu o redirecionamento")

    mock_http(monkeypatch, handler)
    with pytest.raises(InvalidUrlError):
        fetcher.fetch("https://www.kabum.com.br/produto/1")


def test_http_error_falls_back_to_browser(public_dns, monkeypatch):
    """Erro de rede no httpx faz a leitura tentar o navegador."""

    def handler(request):
        """Simula a loja lenta.

        Args:
            request: Requisição feita.

        Raises:
            httpx.ConnectTimeout: Sempre.
        """
        raise httpx.ConnectTimeout("lento")

    mock_http(monkeypatch, handler)
    page = html("multi_offer_pix.html")
    monkeypatch.setattr(fetcher, "_fetch_browser", lambda u: FetchResult(page, u, 200, True))
    assert fetcher.fetch("https://www.kabum.com.br/produto/1").used_browser


def test_block_page_by_title_and_status():
    """Página de bloqueio é reconhecida pelo status ou pelo título."""
    assert fetcher.is_block_page(429, "")
    assert fetcher.is_block_page(200, "<title>Acesso negado</title>")
    assert not fetcher.is_block_page(200, "<title>Mouse Gamer</title>")
    assert not fetcher.is_block_page(200, "<p>sem título</p>")


def fake_playwright(monkeypatch, *, final_url="https://www.kabum.com.br/p/1", status=200,
                    goto_error=None, idle_timeout=False):  # fmt: skip
    """Playwright falso que registra o que o fetcher pediu.

    Args:
        monkeypatch: Fixture do pytest para trocar o módulo.
        final_url: Endereço onde a página termina.
        status: Status HTTP da página.
        goto_error: Mensagem de erro ao abrir a página, se houver.
        idle_timeout: Se a espera pela rede ociosa estoura o tempo.

    Returns:
        Registro com as rotas, o contexto, o endereço aberto e se o navegador fechou.
    """
    log = {"routes": [], "closed": False}
    Error = type("Error", (Exception,), {})
    Timeout = type("TimeoutError", (Error,), {})

    class Page:
        """Página falsa.

        Attributes:
            url: Endereço final da página.
        """

        url = final_url

        def route(self, pattern, handler):
            """Registra o interceptador de requisições.

            Args:
                pattern: Padrão dos endereços.
                handler: Interceptador.
            """
            log["routes"].append(handler)

        def goto(self, url, **kwargs):
            """Abre a página.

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
            return types.SimpleNamespace(status=status)

        def wait_for_load_state(self, state, timeout):
            """Espera a rede ficar ociosa.

            Args:
                state: Estado esperado.
                timeout: Tempo máximo.

            Raises:
                TimeoutError: Quando o teste pediu rede que nunca fica ociosa.
            """
            if idle_timeout:
                raise Timeout("rede nunca ociosa")

        def content(self):
            """HTML da página.

            Returns:
                Uma página mínima com o título "Produto".
            """
            return "<html><title>Produto</title></html>"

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

        chromium = types.SimpleNamespace(launch=lambda headless: Browser())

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
    module.Error, module.TimeoutError = Error, Timeout
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return log


def test_browser_reads_page_and_closes(public_dns, monkeypatch):
    """O navegador lê a página e fecha, mesmo se a rede nunca ficar ociosa."""
    log = fake_playwright(monkeypatch, idle_timeout=True)
    result = fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    assert result.used_browser and result.status == 200 and "Produto" in result.html
    assert log["closed"] and log["context"]["locale"] == "pt-BR"


def test_browser_guard_aborts_internal_requests(public_dns, monkeypatch):
    """O navegador barra requisições para endereços internos e deixa as outras."""
    log = fake_playwright(monkeypatch)
    fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    guard = log["routes"][0]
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

    guard(route("http://127.0.0.1:8765/"))
    guard(route("https://img.kabum.com.br/x.jpg"))
    assert calls == [("abort", "http://127.0.0.1:8765/"),
                     ("continue", "https://img.kabum.com.br/x.jpg")]  # fmt: skip


def test_browser_error_becomes_fetch_error(public_dns, monkeypatch):
    """Erro do navegador vira FetchError, e o navegador fecha."""
    log = fake_playwright(monkeypatch, goto_error="net::ERR_NAME_NOT_RESOLVED")
    with pytest.raises(FetchError, match="Navegador falhou"):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    assert log["closed"]


def test_browser_redirect_to_internal_address_is_refused(public_dns, monkeypatch):
    """Página que termina em endereço interno no navegador é recusada."""
    fake_playwright(monkeypatch, final_url="http://127.0.0.1/admin")
    with pytest.raises(InvalidUrlError):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")


def test_without_playwright_blocked_page_is_reported(monkeypatch):
    """Sem Playwright instalado, a página bloqueada é informada."""
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)  # import falha
    with pytest.raises(BlockedError, match="Playwright"):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")


@pytest.fixture
def fake_driver(monkeypatch):
    """Driver do Playwright falso, para baixar o Chromium sem rede.

    Args:
        monkeypatch: Fixture do pytest para trocar o módulo.
    """
    driver = types.ModuleType("playwright._impl._driver")
    driver.compute_driver_executable = lambda: ("node", "cli.js")
    driver.get_driver_env = lambda: {"PLAYWRIGHT_BROWSERS_PATH": "x"}
    monkeypatch.setitem(sys.modules, "playwright._impl._driver", driver)


@pytest.mark.parametrize(
    ("returncode", "message"), [(0, "Chromium pronto"), (1, "Download do Chromium falhou")]
)
def test_install_browser_reports_result(fake_driver, monkeypatch, caplog, returncode, message):
    """O download do Chromium registra no log se deu certo ou não."""
    calls = []

    def run(command, **kwargs):
        """Registra o comando e devolve o código de saída do teste.

        Args:
            command: Comando executado.
            **kwargs: Ignorados.

        Returns:
            O processo concluído.
        """
        calls.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout="", stderr="sem disco")

    monkeypatch.setattr(fetcher.subprocess, "run", run)
    caplog.set_level("INFO")
    fetcher.install_browser()
    assert calls == [["node", "cli.js", "install", "--only-shell", "chromium"]]
    assert message in caplog.text


def test_install_browser_survives_missing_node(fake_driver, monkeypatch, caplog):
    """Sem o Node do Playwright, o download só registra o erro."""

    def run(*a, **k):
        """Simula o Node ausente.

        Args:
            *a: Ignorados.
            **k: Ignorados.

        Raises:
            OSError: Sempre.
        """
        raise OSError("node não encontrado")

    monkeypatch.setattr(fetcher.subprocess, "run", run)
    fetcher.install_browser()
    assert "Não foi possível baixar o Chromium" in caplog.text
