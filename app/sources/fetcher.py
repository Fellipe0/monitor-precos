"""Busca de páginas: httpx primeiro, Playwright (Chromium) quando a loja bloqueia.

Toda URL passa pela validação contra SSRF, inclusive os redirecionamentos.
"""

import ipaddress
import logging
import random
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.config import settings

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}
BLOCK_STATUS = {403, 429, 503}
BLOCK_WORDS = ("captcha", "robot check", "are you a human", "access denied", "acesso negado")
PRODUCT_DATA = re.compile(
    r'"@type"\s*:\s*\[?\s*"(Product|ProductGroup|IndividualProduct)"|schema\.org/Product'
    r'|product:price|id="productTitle"',  # productTitle: Amazon, que não usa schema.org
    re.IGNORECASE,
)


class FetchError(Exception):
    """Não foi possível abrir a página."""

    pass


class BlockedError(FetchError):
    """A loja bloqueou a leitura da página."""

    pass


class InvalidUrlError(FetchError):
    """Link recusado: esquema, host ou porta inválidos, ou endereço interno."""

    pass


@dataclass
class FetchResult:
    """Página lida.

    Attributes:
        html: HTML da página.
        final_url: Endereço final, depois dos redirecionamentos.
        status: Status HTTP.
        used_browser: Se foi lida pelo Chromium (Playwright).
    """

    html: str
    final_url: str
    status: int
    used_browser: bool


@lru_cache(maxsize=512)
def _host_is_public(host: str, port: int) -> bool:
    """Diz se todos os endereços do host são públicos (resultado em cache).

    Args:
        host: Nome do host.
        port: Porta.

    Returns:
        False se algum endereço é do PC ou da rede local.

    Raises:
        InvalidUrlError: O host não resolve.
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise InvalidUrlError(f"Não foi possível resolver {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:  # ::ffff:127.0.0.1 também é o próprio PC
            ip = ip.ipv4_mapped
        if not ip.is_global:
            return False
    return True


def validate_url(url: str) -> None:
    """Só aceita http/https para hosts públicos.

    Assim um link malicioso não alcança o PC nem a rede local.

    shortcut: o host é resolvido de novo na conexão (DNS rebinding passaria); suficiente
    para links colados à mão num app local.

    Args:
        url: Link a validar.

    Raises:
        InvalidUrlError: Esquema, host ou porta inválidos, ou endereço interno.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise InvalidUrlError("Só são aceitos links http ou https.")
    host = parts.hostname
    if not host:
        raise InvalidUrlError("Link sem endereço de site.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise InvalidUrlError("Porta inválida no link.") from exc
    if not _host_is_public(host.lower(), port):
        raise InvalidUrlError("Endereços internos (PC ou rede local) não são permitidos.")


_last_request: dict[str, float] = {}
_rate_lock = threading.Lock()


def _wait_turn(url: str) -> None:
    """Espera a vez do domínio: uma requisição a cada REQUEST_MIN_DELAY_SECONDS (+0–2s).

    Args:
        url: Link que será aberto.
    """
    domain = (urlsplit(url).hostname or "").removeprefix("www.")
    gap = settings.request_min_delay_seconds + random.uniform(0, 2)
    with _rate_lock:
        now = time.monotonic()
        start = max(now, _last_request.get(domain, float("-inf")) + gap)
        _last_request[domain] = start
    if start > now:
        time.sleep(start - now)


def has_product_data(html: str) -> bool:
    """Diz se o HTML tem dados de produto (schema.org, OpenGraph ou Amazon).

    Args:
        html: HTML da página.

    Returns:
        True se há dados de produto.
    """
    return bool(PRODUCT_DATA.search(html))


def is_block_page(status: int, html: str) -> bool:
    """Diz se a resposta é uma página de bloqueio (status ou captcha no título).

    Args:
        status: Status HTTP.
        html: HTML da página.

    Returns:
        True se a loja bloqueou.
    """
    if status in BLOCK_STATUS:
        return True
    title_node = HTMLParser(html).css_first("title")
    title = title_node.text().lower() if title_node else ""
    return any(word in title for word in BLOCK_WORDS)


def _check_request(request: httpx.Request) -> None:
    """Hook do httpx: valida cada requisição, inclusive os redirecionamentos.

    Args:
        request: Requisição prestes a sair.

    Raises:
        InvalidUrlError: O destino não é permitido.
    """
    validate_url(str(request.url))


def _fetch_http(url: str) -> FetchResult:
    """Lê a página com httpx.

    Args:
        url: Link da página.

    Returns:
        A página lida.
    """
    with httpx.Client(
        headers=HEADERS,
        timeout=15,
        follow_redirects=True,
        event_hooks={"request": [_check_request]},
    ) as client:
        response = client.get(url)
    return FetchResult(response.text, str(response.url), response.status_code, False)


def _fetch_browser(url: str) -> FetchResult:
    """Lê a página com o Chromium (Playwright), barrando endereços internos.

    Args:
        url: Link da página.

    Returns:
        A página lida.

    Raises:
        BlockedError: O Playwright não está instalado.
        FetchError: O navegador falhou ao abrir a página.
        InvalidUrlError: A página terminou num endereço não permitido.
    """
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BlockedError("Página bloqueada e Playwright não está instalado.") from exc

    def guard(route):
        """Deixa passar só requisições para endereços permitidos.

        Args:
            route: Rota interceptada pelo Playwright.

        Returns:
            O resultado de abortar ou seguir a requisição.
        """
        try:
            validate_url(route.request.url)
        except InvalidUrlError:
            return route.abort()
        return route.continue_()

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_context(user_agent=USER_AGENT, locale="pt-BR").new_page()
                page.route(re.compile(r"^https?://"), guard)
                response = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15_000)
                except PlaywrightTimeout:
                    pass  # lojas com rastreadores nunca ficam ociosas; o conteúdo já carregou
                html, final_url = page.content(), page.url
                status = response.status if response else 0
            finally:
                browser.close()
    except PlaywrightError as exc:
        raise FetchError(f"Navegador falhou ao abrir a página: {exc}") from exc
    validate_url(final_url)
    return FetchResult(html, final_url, status, True)


def install_browser() -> None:
    """App instalado: baixa o Chromium do Playwright (PLAYWRIGHT_BROWSERS_PATH) se faltar.

    Já instalado, o Playwright só confere e sai. Até terminar, página bloqueada dá
    FetchError. Falhas só vão para o log.
    """
    # shortcut: API interna do Playwright (é o que `playwright install` usa); revisar ao atualizar.
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    node, cli = compute_driver_executable()
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # sem console piscando
    try:
        result = subprocess.run(
            [node, cli, "install", "--only-shell", "chromium"],
            env=get_driver_env(),
            capture_output=True,
            text=True,
            creationflags=flags,
        )
    except OSError:
        log.exception("Não foi possível baixar o Chromium")
        return
    if result.returncode:
        log.error("Download do Chromium falhou: %s", result.stderr.strip() or result.stdout.strip())
    else:
        log.info("Chromium pronto")


def resolve(url: str, transport: httpx.BaseTransport | None = None) -> str:
    """Endereço final de um link curto (bit.ly, amzn.to, meli.la…), sem ler a página.

    Segue os redirecionamentos HTTP mesmo que a loja no fim responda 403: o que importa é
    para onde o link vai. Encurtador fora do ar devolve o próprio link (a leitura normal
    tenta).

    Args:
        url: Link curto.
        transport: Transporte HTTP; trocado nos testes.

    Returns:
        O endereço final.

    Raises:
        InvalidUrlError: O link ou um redirecionamento não é permitido.
    """
    validate_url(url)
    _wait_turn(url)
    try:
        with httpx.Client(
            headers=HEADERS,
            timeout=15,
            follow_redirects=True,
            event_hooks={"request": [_check_request]},
            transport=transport,
        ) as client:
            with client.stream("GET", url) as response:
                return str(response.url)
    except httpx.HTTPError as exc:
        log.info("Não deu para seguir o link curto %s (%s)", url, exc)
        return url


def fetch_html(url: str, transport: httpx.BaseTransport | None = None) -> FetchResult:
    """Lê uma página só com httpx, sem o Chromium: para páginas que não são de loja.

    Valida o link e cada redirecionamento (SSRF) e respeita o intervalo mínimo por domínio,
    como a leitura das lojas.

    Args:
        url: Link da página.
        transport: Transporte HTTP; trocado nos testes.

    Returns:
        A página lida, com o endereço final depois dos redirecionamentos.

    Raises:
        InvalidUrlError: O link ou um redirecionamento não é permitido.
        httpx.HTTPError: Falha de rede.
    """
    validate_url(url)
    _wait_turn(url)
    with httpx.Client(
        headers=HEADERS,
        timeout=15,
        follow_redirects=True,
        event_hooks={"request": [_check_request]},
        transport=transport,
    ) as client:
        response = client.get(url)
    return FetchResult(response.text, str(response.url), response.status_code, False)


def fetch(url: str) -> FetchResult:
    """Lê a página: httpx primeiro, Chromium quando a loja bloqueia ou faltam dados.

    Args:
        url: Link da página.

    Returns:
        A página lida (sem dados de produto, quem avisa é o parser).

    Raises:
        InvalidUrlError: O link não é permitido.
        BlockedError: A loja bloqueou também o navegador.
        FetchError: O navegador falhou ao abrir a página.
    """
    validate_url(url)
    _wait_turn(url)
    try:
        result = _fetch_http(url)
        if not is_block_page(result.status, result.html) and has_product_data(result.html):
            return result
        log.info("httpx bloqueado ou sem dados (%s) em %s; tentando navegador", result.status, url)
    except InvalidUrlError:
        raise
    except httpx.HTTPError as exc:
        log.info("httpx falhou em %s (%s); tentando navegador", url, exc)
    result = _fetch_browser(url)
    if is_block_page(result.status, result.html):
        raise BlockedError(f"A loja bloqueou a leitura da página (HTTP {result.status}).")
    return result  # sem dados de produto, quem avisa é o parser
