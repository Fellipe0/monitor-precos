"""Navegador do app: abre uma página no Chromium e guarda as respostas JSON que interessam.

Serve para qualquer site que só mostra os dados depois de rodar o JavaScript da página (a
MaxMilhas, por exemplo, busca as ofertas numa API depois de abrir). Usa o mesmo Chromium sem
janela que o app já baixa para as lojas (fetcher.install_browser), se apresenta como ele é
(sem trocar o user agent) e barra endereços internos como o fetcher.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.sources.fetcher import BlockedError, FetchError, InvalidUrlError, validate_url

STEP_MS = 500


@dataclass
class Visit:
    """Uma página visitada.

    Attributes:
        html: HTML da página no fim da visita.
        final_url: Endereço final, depois dos redirecionamentos.
        status: Status HTTP da página.
        responses: As respostas JSON pedidas, na ordem em que chegaram: (endereço, JSON).
    """

    html: str
    final_url: str
    status: int
    responses: list[tuple[str, object]] = field(default_factory=list)


def _wait(page: object, arrived: Callable[[], int], quiet_seconds: float,
          timeout_seconds: float) -> None:  # fmt: skip
    """Espera as respostas pedidas: até elas pararem de chegar ou o tempo acabar.

    Args:
        page: Página do Playwright.
        arrived: Quantas respostas pedidas chegaram até agora.
        quiet_seconds: Silêncio, depois da última resposta, que encerra a espera.
        timeout_seconds: Tempo máximo, contado do início da espera.
    """
    start = last = time.monotonic()
    count = arrived()
    while (now := time.monotonic()) - start < timeout_seconds:
        if count and now - last >= quiet_seconds:
            return
        page.wait_for_timeout(STEP_MS)
        if arrived() != count:
            count, last = arrived(), time.monotonic()


def visit(url: str, wanted: Callable[[str], bool], *, quiet_seconds: float = 4,
          timeout_seconds: float = 60) -> Visit:  # fmt: skip
    """Abre a página no Chromium sem janela e guarda as respostas JSON pedidas.

    Args:
        url: Link da página.
        wanted: Diz, pelo endereço, se uma resposta interessa.
        quiet_seconds: Silêncio, depois da última resposta pedida, que encerra a visita.
        timeout_seconds: Tempo máximo de espera pelas respostas.

    Returns:
        A página e as respostas pedidas.

    Raises:
        BlockedError: O Playwright não está instalado.
        FetchError: O navegador falhou ao abrir a página.
        InvalidUrlError: O link ou o endereço final não é permitido.
    """
    validate_url(url)
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BlockedError("O navegador do app não está instalado (Playwright).") from exc

    def guard(route: object) -> object:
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

    caught: list[object] = []
    try:
        with sync_playwright() as pw:
            chromium = pw.chromium.launch(headless=True)
            try:
                page = chromium.new_context(
                    locale="pt-BR", timezone_id="America/Sao_Paulo"
                ).new_page()
                page.route(re.compile(r"^https?://"), guard)
                page.on("response", lambda r: caught.append(r) if wanted(r.url) else None)
                response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                _wait(page, lambda: len(caught), quiet_seconds, timeout_seconds)
                result = Visit(page.content(), page.url, response.status if response else 0)
                for item in caught:
                    try:
                        result.responses.append((item.url, item.json()))
                    except Exception:  # corpo que não é JSON (ou já sumiu): fica de fora
                        continue
            finally:
                chromium.close()
    except PlaywrightError as exc:
        raise FetchError(f"O navegador falhou ao abrir a página: {exc}") from exc
    validate_url(result.final_url)
    return result
