"""Fontes de dados: escolha do adapter por loja e leitura de uma página de produto."""

import importlib
from types import ModuleType
from urllib.parse import urlsplit

from sqlmodel import Session, select

from app.models import Store
from app.sources import fetcher
from app.sources.base import ProductData


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def domain_matches(host: str, domain: str) -> bool:
    host = host.lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


def find_store(session: Session, url: str) -> Store | None:
    host = domain_of(url)
    for store in session.exec(select(Store)).all():
        if domain_matches(host, store.domain):
            return store
    return None


def get_adapter(name: str) -> ModuleType:
    if name in ("generic_jsonld", "mercadolivre"):
        return importlib.import_module(f"app.sources.{name}")
    return importlib.import_module(f"app.sources.stores.{name}")


def load_product(url: str, adapter_name: str = "generic_jsonld") -> ProductData:
    """Dados atuais de um produto: API do adapter, se houver, senão a página."""
    adapter = get_adapter(adapter_name)
    direct = getattr(adapter, "fetch", None)
    if direct is not None:
        data = direct(url)
        if data is not None:
            return data
    result = fetcher.fetch(url)
    return adapter.parse(result.html, result.final_url)
