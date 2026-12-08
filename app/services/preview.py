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
    unwrap_login_wall,
)
from app.sources.base import ProductData


@dataclass
class PreviewResult:
    data: ProductData
    store: Store | None  # None: loja nova (entra na lista ao salvar)
    # Loja que bloqueia leitura: o nome veio do link e o preço vem da busca do Google.
    price_from_search: bool = False
    # O link não traz o nome e a página não pode ser lida: a pessoa digita o nome.
    needs_title: bool = False


def _from_link(url: str, store: Store | None, title: str | None) -> PreviewResult:
    domain = store.domain if store else site_domain(url)
    data = ProductData(title=title or "", url=canonical_url(url), store_domain=domain)
    return PreviewResult(data=data, store=store, price_from_search=True, needs_title=not title)


def preview(session: Session, url: str, follow: bool = True) -> PreviewResult:
    store = find_store(session, url)
    if store is None and follow:
        # Link curto (bit.ly, amzn.to, meli.la…) ou loja desconhecida: primeiro descobre para
        # onde o link vai, e decide pela loja de destino (que pode bloquear leitura).
        final = unwrap_login_wall(fetcher.resolve(url))
        if final != url:
            return preview(session, final, follow=False)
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
