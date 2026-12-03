"""Link colado pelo usuário → dados do produto para confirmar antes de salvar."""

from dataclasses import dataclass

from sqlmodel import Session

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
)
from app.sources.base import ParseError, ProductData


@dataclass
class PreviewResult:
    data: ProductData
    store: Store | None  # None: loja nova (entra na lista ao salvar)
    # Loja que bloqueia leitura: o nome veio do link e o preço vem da busca do Google.
    price_from_search: bool = False


def _from_link(url: str, store: Store | None, title: str) -> PreviewResult:
    domain = store.domain if store else site_domain(url)
    data = ProductData(title=title, url=canonical_url(url), store_domain=domain)
    return PreviewResult(data=data, store=store, price_from_search=True)


def preview(session: Session, url: str) -> PreviewResult:
    store = find_store(session, url)
    if store is not None and not page_readable(store.adapter):
        title = title_from_url(url)
        if title is None:
            raise ParseError(
                "Esta loja não deixa ler a página e o link não traz o nome do produto."
            )
        return _from_link(url, store, title)
    try:
        if store is not None:
            return PreviewResult(data=load_product(url, store.adapter), store=store)
        # Link curto (a.co, amzn.to…) ou de loja desconhecida: o leitor certo depende de onde
        # o link vai parar, então abre primeiro e escolhe a loja pelo endereço final.
        page = fetcher.fetch(url)
        store = find_store(session, page.final_url)
        adapter = get_adapter(store.adapter if store else "generic_jsonld")
        return PreviewResult(data=adapter.parse(page.html, page.final_url), store=store)
    except fetcher.BlockedError:
        # O site bloqueou a leitura: segue com o nome do link e o preço da busca do Google.
        title = title_from_url(url)
        if title is None:
            raise
        return _from_link(url, store, title)
