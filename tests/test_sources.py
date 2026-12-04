"""Escolha do leitor por loja e leitura de uma página de produto (tudo simulado)."""

from decimal import Decimal

import pytest

from app import sources
from app.sources import generic_jsonld, mercadolivre
from app.sources.base import PageReadingBlocked, ProductData
from app.sources.fetcher import FetchResult
from helpers import html


def test_store_without_page_reading_is_refused():
    with pytest.raises(PageReadingBlocked):
        sources.load_product("https://www.magazineluiza.com.br/x/p/1/", "google_shopping")


def test_generic_store_reads_the_page(monkeypatch):
    url = "https://www.kabum.com.br/produto/1"
    monkeypatch.setattr(
        sources.fetcher, "fetch",
        lambda u: FetchResult(html("multi_offer_pix.html"), u, 200, False),
    )  # fmt: skip
    data = sources.load_product(url)
    assert data.title and data.price_cash is not None


def test_api_adapter_is_used_before_the_page(monkeypatch):
    from_api = ProductData(title="Rtx", url="u", store_domain="mercadolivre.com.br",
                           price_cash=Decimal("10"))  # fmt: skip
    monkeypatch.setattr(mercadolivre, "enabled", lambda: True)
    monkeypatch.setattr(mercadolivre, "fetch", lambda url: from_api)
    monkeypatch.setattr(sources.fetcher, "fetch", lambda u: pytest.fail("leu a página"))
    assert sources.load_product("https://produto.mercadolivre.com.br/MLB-1", "mercadolivre") is (
        from_api
    )


def test_api_without_answer_falls_back_to_the_page(monkeypatch):
    monkeypatch.setattr(mercadolivre, "enabled", lambda: True)
    monkeypatch.setattr(mercadolivre, "fetch", lambda url: None)
    monkeypatch.setattr(
        sources.fetcher, "fetch",
        lambda u: FetchResult(html("multi_offer_pix.html"), u, 200, False),
    )  # fmt: skip
    data = sources.load_product("https://produto.mercadolivre.com.br/MLB-1", "mercadolivre")
    assert data.price_cash is not None


def test_get_adapter_by_name():
    assert sources.get_adapter("generic_jsonld") is generic_jsonld
    assert sources.get_adapter("amazon").__name__ == "app.sources.stores.amazon"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://secure3.fastshop.com.br/p/1", "fastshop.com.br"),
        ("https://www.loja.com/p", "loja.com"),
        ("https://loja.com.br/p", "loja.com.br"),
    ],
)
def test_site_domain(url, expected):
    assert sources.site_domain(url) == expected


def test_canonical_url_drops_tracking_and_normalizes_amazon():
    assert sources.canonical_url("https://WWW.Kabum.com.br/p/1?utm=x#a") == (
        "https://www.kabum.com.br/p/1"
    )
    assert sources.canonical_url("https://www.amazon.com.br/Mouse/dp/b0abc12345/ref=x?th=1") == (
        "https://www.amazon.com.br/dp/B0ABC12345"
    )


def test_title_from_url():
    url = "https://www.loja.com.br/cooktop-de-inducao-5-bocas-dako/p/dk40/"
    assert sources.title_from_url(url) == "Cooktop de inducao 5 bocas dako"
    assert sources.title_from_url("https://www.loja.com.br/p/123") is None


def test_ensure_store_creates_once(session):
    first = sources.ensure_store(session, "https://www.novaloja.com.br/p/1", name=" Nova Loja ")
    again = sources.ensure_store(session, "https://img.novaloja.com.br/x")
    assert first.id == again.id and first.name == "Nova Loja"
    assert first.adapter == "google_shopping"
