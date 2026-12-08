import socket

import httpx
import pytest

from app.config import settings
from app.sources import fetcher
from app.sources.fetcher import BlockedError, FetchResult, InvalidUrlError, validate_url
from helpers import html


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/arquivo",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://127.0.0.1:8765/",
        "http://localhost/",
        "http://10.0.0.5/",
        "http://192.168.0.1/admin",
        "http://172.16.3.4/",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "https:///sem-host",
    ],
)
def test_rejects_non_public_urls(url):
    with pytest.raises(InvalidUrlError):
        validate_url(url)


def test_accepts_public_ip_literal():
    validate_url("https://8.8.8.8/produto")


def _fake_dns(ip):
    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    return getaddrinfo


def test_rejects_hostname_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("192.168.1.10"))
    with pytest.raises(InvalidUrlError):
        validate_url("https://intranet.example.com/")


def test_accepts_hostname_resolving_to_public_ip(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    validate_url("https://www.kabum.com.br/produto/1")


def test_redirect_to_internal_address_is_blocked():
    # o hook roda em toda requisição do httpx, inclusive nos redirecionamentos
    with pytest.raises(InvalidUrlError):
        fetcher._check_request(httpx.Request("GET", "http://127.0.0.1/admin"))


def test_falls_back_to_browser_when_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    url = "https://www.kabum.com.br/produto/1"
    monkeypatch.setattr(
        fetcher, "_fetch_http", lambda u: FetchResult("<title>x</title>", u, 403, False)
    )
    monkeypatch.setattr(
        fetcher, "_fetch_browser", lambda u: FetchResult(html("multi_offer_pix.html"), u, 200, True)
    )
    result = fetcher.fetch(url)
    assert result.used_browser


def test_browser_block_page_raises(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    url = "https://www.amazon.com.br/dp/X"
    monkeypatch.setattr(fetcher, "_fetch_http", lambda u: FetchResult("", u, 503, False))
    captcha = "<html><head><title>Robot Check</title></head></html>"
    monkeypatch.setattr(fetcher, "_fetch_browser", lambda u: FetchResult(captcha, u, 200, True))
    with pytest.raises(BlockedError):
        fetcher.fetch(url)


def test_rate_limit_per_domain(monkeypatch):
    sleeps = []
    monkeypatch.setattr(settings, "request_min_delay_seconds", 4)
    monkeypatch.setattr(fetcher.random, "uniform", lambda a, b: 0)
    monkeypatch.setattr(fetcher.time, "sleep", sleeps.append)
    monkeypatch.setattr(fetcher, "_last_request", {})
    fetcher._wait_turn("https://www.magazineluiza.com.br/a")
    fetcher._wait_turn("https://magazineluiza.com.br/b")  # mesmo domínio, com ou sem www
    fetcher._wait_turn("https://www.kabum.com.br/c")  # outro domínio não espera
    assert len(sleeps) == 1 and 3.9 < sleeps[0] <= 4


def _shortener(request):
    if request.url.host == "bit.ly":
        return httpx.Response(301, headers={"Location": "https://t.co/x"})
    if request.url.host == "t.co":
        return httpx.Response(302, headers={"Location": "https://www.magazineluiza.com.br/p/1/"})
    return httpx.Response(403, text="<title>Acesso negado</title>")


def test_resolve_follows_every_redirect_even_if_the_store_blocks(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    monkeypatch.setattr(fetcher, "_wait_turn", lambda url: None)
    transport = httpx.MockTransport(_shortener)
    final = fetcher.resolve("https://bit.ly/3xYz", transport=transport)
    assert final == "https://www.magazineluiza.com.br/p/1/"


def test_resolve_keeps_the_link_when_the_shortener_fails(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    monkeypatch.setattr(fetcher, "_wait_turn", lambda url: None)

    def down(request):
        raise httpx.ConnectError("fora do ar")

    url = "https://bit.ly/3xYz"
    assert fetcher.resolve(url, transport=httpx.MockTransport(down)) == url


def test_resolve_never_follows_to_an_internal_address(monkeypatch):
    def dns(host, port, *args, **kwargs):
        ip = "127.0.0.1" if host == "localhost" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setattr(fetcher, "_wait_turn", lambda url: None)
    fetcher._host_is_public.cache_clear()
    to_pc = httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"Location": "http://localhost/admin"})
    )
    with pytest.raises(InvalidUrlError):
        fetcher.resolve("https://bit.ly/mau", transport=to_pc)
