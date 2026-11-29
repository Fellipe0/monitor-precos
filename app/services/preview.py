"""Link colado pelo usuário → dados do produto para confirmar antes de salvar."""

from dataclasses import dataclass

from sqlmodel import Session

from app.models import Store
from app.sources import find_store, load_product
from app.sources.base import ProductData


@dataclass
class PreviewResult:
    data: ProductData
    store: Store | None  # None: loja fora da lista aprovada (preview permitido, sem monitorar)


def preview(session: Session, url: str) -> PreviewResult:
    store = find_store(session, url)
    data = load_product(url, store.adapter if store else "generic_jsonld")
    if store is None:  # o link pode ter redirecionado para uma loja conhecida
        store = find_store(session, data.url)
    return PreviewResult(data=data, store=store)
