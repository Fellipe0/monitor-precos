"""Caminhos do fetcher que tocam o mundo de fora, todos simulados: httpx, Chromium e o
download do navegador."""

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
    def getaddrinfo(host, port, *args, **kwargs):
        ip = "127.0.0.1" if host in ("localhost", "127.0.0.1") else PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def mock_http(monkeypatch, handler):
    real_client = httpx.Client

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(fetcher.httpx, "Client", client)


def test_unresolvable_host_is_invalid(monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror("sem nome")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(InvalidUrlError, match="resolver"):
        fetcher.validate_url("https://nao-existe.invalid/")


def test_invalid_port_is_rejected():
    with pytest.raises(InvalidUrlError, match="Porta"):
        fetcher.validate_url("https://8.8.8.8:99999/")


def test_http_page_with_product_data_skips_browser(public_dns, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, text=html("multi_offer_pix.html"))

    mock_http(monkeypatch, handler)
    monkeypatch.setattr(fetcher, "_fetch_browser", lambda u: pytest.fail("abriu navegador"))
    result = fetcher.fetch("https://www.kabum.com.br/produto/1")
    assert result.status == 200 and not result.used_browser
    assert seen == [fetcher.USER_AGENT]


def test_http_redirect_to_internal_address_is_refused(public_dns, monkeypatch):
    def handler(request):
        if request.url.host == "www.kabum.com.br":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        return pytest.fail("seguiu o redirecionamento")

    mock_http(monkeypatch, handler)
    with pytest.raises(InvalidUrlError):
        fetcher.fetch("https://www.kabum.com.br/produto/1")


def test_http_error_falls_back_to_browser(public_dns, monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("lento")

    mock_http(monkeypatch, handler)
    page = html("multi_offer_pix.html")
    monkeypatch.setattr(fetcher, "_fetch_browser", lambda u: FetchResult(page, u, 200, True))
    assert fetcher.fetch("https://www.kabum.com.br/produto/1").used_browser


def test_block_page_by_title_and_status():
    assert fetcher.is_block_page(429, "")
    assert fetcher.is_block_page(200, "<title>Acesso negado</title>")
    assert not fetcher.is_block_page(200, "<title>Mouse Gamer</title>")
    assert not fetcher.is_block_page(200, "<p>sem título</p>")


def fake_playwright(monkeypatch, *, final_url="https://www.kabum.com.br/p/1", status=200,
                    goto_error=None, idle_timeout=False):  # fmt: skip
    """Playwright falso que registra o que o fetcher pediu."""
    log = {"routes": [], "closed": False}
    Error = type("Error", (Exception,), {})
    Timeout = type("TimeoutError", (Error,), {})

    class Page:
        url = final_url

        def route(self, pattern, handler):
            log["routes"].append(handler)

        def goto(self, url, **kwargs):
            if goto_error:
                raise Error(goto_error)
            log["goto"] = url
            return types.SimpleNamespace(status=status)

        def wait_for_load_state(self, state, timeout):
            if idle_timeout:
                raise Timeout("rede nunca ociosa")

        def content(self):
            return "<html><title>Produto</title></html>"

    class Browser:
        def new_context(self, **kwargs):
            log["context"] = kwargs
            return types.SimpleNamespace(new_page=Page)

        def close(self):
            log["closed"] = True

    class PW:
        chromium = types.SimpleNamespace(launch=lambda headless: Browser())

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = PW
    module.Error, module.TimeoutError = Error, Timeout
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return log


def test_browser_reads_page_and_closes(public_dns, monkeypatch):
    log = fake_playwright(monkeypatch, idle_timeout=True)
    result = fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    assert result.used_browser and result.status == 200 and "Produto" in result.html
    assert log["closed"] and log["context"]["locale"] == "pt-BR"


def test_browser_guard_aborts_internal_requests(public_dns, monkeypatch):
    log = fake_playwright(monkeypatch)
    fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    guard = log["routes"][0]
    calls = []

    def route(url):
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
    log = fake_playwright(monkeypatch, goto_error="net::ERR_NAME_NOT_RESOLVED")
    with pytest.raises(FetchError, match="Navegador falhou"):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")
    assert log["closed"]


def test_browser_redirect_to_internal_address_is_refused(public_dns, monkeypatch):
    fake_playwright(monkeypatch, final_url="http://127.0.0.1/admin")
    with pytest.raises(InvalidUrlError):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")


def test_without_playwright_blocked_page_is_reported(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)  # import falha
    with pytest.raises(BlockedError, match="Playwright"):
        fetcher._fetch_browser("https://www.kabum.com.br/p/1")


@pytest.fixture
def fake_driver(monkeypatch):
    driver = types.ModuleType("playwright._impl._driver")
    driver.compute_driver_executable = lambda: ("node", "cli.js")
    driver.get_driver_env = lambda: {"PLAYWRIGHT_BROWSERS_PATH": "x"}
    monkeypatch.setitem(sys.modules, "playwright._impl._driver", driver)


@pytest.mark.parametrize(
    ("returncode", "message"), [(0, "Chromium pronto"), (1, "Download do Chromium falhou")]
)
def test_install_browser_reports_result(fake_driver, monkeypatch, caplog, returncode, message):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout="", stderr="sem disco")

    monkeypatch.setattr(fetcher.subprocess, "run", run)
    caplog.set_level("INFO")
    fetcher.install_browser()
    assert calls == [["node", "cli.js", "install", "--only-shell", "chromium"]]
    assert message in caplog.text


def test_install_browser_survives_missing_node(fake_driver, monkeypatch, caplog):
    def run(*a, **k):
        raise OSError("node não encontrado")

    monkeypatch.setattr(fetcher.subprocess, "run", run)
    fetcher.install_browser()
    assert "Não foi possível baixar o Chromium" in caplog.text
