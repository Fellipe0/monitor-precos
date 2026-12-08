"""Link colado pelo usuário → dados do produto para confirmar antes de salvar."""

import logging
from dataclasses import dataclass

from sqlmodel import Session

from app.db import STORES
from app.models import Store
from app.sources import (
    canonical_url,
    fetcher,
    find_store,
    get_adapter,
    load_product,
    page_readable,
    site_domain,
    title_from_url,
    unwrap_login_wall,
)
from app.sources.base import ProductData

log = logging.getLogger(__name__)

FOUND_BY_SEARCH = "google_shopping"
# Lojas que o app já sabe que bloqueiam (Magalu, Casas Bahia): nem tenta abrir.
SEEDED = {slug for slug, _name, _domain, adapter in STORES if adapter == FOUND_BY_SEARCH}


@dataclass
class PreviewResult:
    """Prévia do produto mostrada antes de salvar.

    Attributes:
        data: Dados lidos do link ou da página.
        store: Loja do link; None para loja nova (entra na lista ao salvar).
        price_from_search: Loja que bloqueia leitura: o nome veio do link e o preço vem
            da busca do Google.
        needs_title: O link não traz o nome e a página não pode ser lida: a pessoa
            digita o nome.
    """

    data: ProductData
    store: Store | None  # None: loja nova (entra na lista ao salvar)
    # Loja que bloqueia leitura: o nome veio do link e o preço vem da busca do Google.
    price_from_search: bool = False
    # O link não traz o nome e a página não pode ser lida: a pessoa digita o nome.
    needs_title: bool = False


def _from_link(url: str, store: Store | None, title: str | None) -> PreviewResult:
    """Monta a prévia só com o que o link diz, sem abrir a página.

    Args:
        url: Link colado.
        store: Loja do link, se conhecida.
        title: Nome tirado do link, se houver.

    Returns:
        Prévia com o preço vindo da busca e, sem nome, pedindo que a pessoa o digite.
    """
    domain = store.domain if store else site_domain(url)
    data = ProductData(title=title or "", url=canonical_url(url), store_domain=domain)
    return PreviewResult(data=data, store=store, price_from_search=True, needs_title=not title)


def _try_reading(url: str) -> ProductData | None:
    """Tenta ler a página de uma loja que foi achada pela busca.

    Args:
        url: Link da página.

    Returns:
        Os dados do produto, ou None se a página não abriu ou veio sem preço.
    """
    try:
        data = load_product(url, "generic_jsonld")
    except Exception as exc:  # bloqueou, não abriu ou página fora do padrão: fica a busca
        log.info("Página de loja achada pela busca não abriu (%s): %s", url, exc)
        return None
    return data if data.price_cash is not None else None


def preview(session: Session, url: str, follow: bool = True) -> PreviewResult:
    """Lê o link colado e devolve os dados do produto para confirmar.

    Link curto ou de loja desconhecida é seguido até o endereço final, e o leitor é
    escolhido pela loja de destino. Loja que bloqueia leitura não é aberta.

    Args:
        session: Sessão do banco.
        url: Link colado pelo usuário.
        follow: Se deve seguir redirecionamentos para descobrir a loja de destino.

    Returns:
        A prévia do produto.

    Raises:
        fetcher.BlockedError: O site bloqueou a leitura e o link não traz o nome.
        ParseError: A página não tem dados de produto.
    """
    store = find_store(session, url)
    if store is None and follow:
        # Link curto (bit.ly, amzn.to, meli.la…) ou loja desconhecida: primeiro descobre para
        # onde o link vai, e decide pela loja de destino (que pode bloquear leitura).
        final = unwrap_login_wall(fetcher.resolve(url))
        if final != url:
            return preview(session, final, follow=False)
    if store is not None and store.adapter == FOUND_BY_SEARCH and store.slug not in SEEDED:
        # Loja que entrou pela busca: o app nunca tentou abrir a página dela. O link colado é
        # a chance de tentar; se abrir com preço, a loja passa a ser lida ao salvar.
        data = _try_reading(url)
        if data is not None:
            return PreviewResult(data=data, store=store)
    if store is not None and not page_readable(store.adapter):
        return _from_link(url, store, title_from_url(url))
    try:
        if store is not None:
            return PreviewResult(data=load_product(url, store.adapter), store=store)
        # Link curto (a.co, amzn.to…) ou de loja desconhecida: o leitor certo depende de onde
        # o link vai parar, então abre primeiro e escolhe a loja pelo endereço final.
        page = fetcher.fetch(url)
        product_url = unwrap_login_wall(page.final_url)
        if product_url != page.final_url:  # a loja pediu login no lugar do produto
            return preview(session, product_url, follow=False)
        store = find_store(session, page.final_url)
        adapter = get_adapter(store.adapter if store else "generic_jsonld")
        return PreviewResult(data=adapter.parse(page.html, page.final_url), store=store)
    except fetcher.BlockedError:
        # O site bloqueou a leitura: segue com o nome do link e o preço da busca do Google.
        title = title_from_url(url)
        if title is None:
            raise
        return _from_link(url, store, title)
