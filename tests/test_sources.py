"""Escolha do leitor por loja e leitura de uma página de produto (tudo simulado)."""

from decimal import Decimal

import pytest

from app import sources
from app.sources import generic_jsonld, mercadolivre
from app.sources.base import PageReadingBlocked, ProductData
from app.sources.fetcher import FetchResult
from helpers import html


def test_store_without_page_reading_is_refused():
    """Loja que bloqueia leitura nunca tem a página aberta."""
    with pytest.raises(PageReadingBlocked):
        sources.load_product("https://www.magazineluiza.com.br/x/p/1/", "google_shopping")


def test_generic_store_reads_the_page(monkeypatch):
    """Loja genérica tem os dados lidos da página."""
    url = "https://www.kabum.com.br/produto/1"
    monkeypatch.setattr(
        sources.fetcher, "fetch",
        lambda u: FetchResult(html("multi_offer_pix.html"), u, 200, False),
    )  # fmt: skip
    data = sources.load_product(url)
    assert data.title and data.price_cash is not None


def test_api_adapter_is_used_before_the_page(monkeypatch):
    """Leitor com API é usado antes de abrir a página."""
    from_api = ProductData(title="Rtx", url="u", store_domain="mercadolivre.com.br",
                           price_cash=Decimal("10"))  # fmt: skip
    monkeypatch.setattr(mercadolivre, "enabled", lambda: True)
    monkeypatch.setattr(mercadolivre, "fetch", lambda url: from_api)
    monkeypatch.setattr(sources.fetcher, "fetch", lambda u: pytest.fail("leu a página"))
    assert sources.load_product("https://produto.mercadolivre.com.br/MLB-1", "mercadolivre") is (
        from_api
    )


def test_api_without_answer_falls_back_to_the_page(monkeypatch):
    """API sem resposta faz o app ler a página."""
    monkeypatch.setattr(mercadolivre, "enabled", lambda: True)
    monkeypatch.setattr(mercadolivre, "fetch", lambda url: None)
    monkeypatch.setattr(
        sources.fetcher, "fetch",
        lambda u: FetchResult(html("multi_offer_pix.html"), u, 200, False),
    )  # fmt: skip
    data = sources.load_product("https://produto.mercadolivre.com.br/MLB-1", "mercadolivre")
    assert data.price_cash is not None


def test_get_adapter_by_name():
    """O leitor é carregado pelo nome guardado na loja."""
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
    """O domínio do site sai sem subdomínio, com sufixos como .com.br."""
    assert sources.site_domain(url) == expected


def test_canonical_url_drops_tracking_and_normalizes_amazon():
    """O link canônico tira rastreio e deixa o da Amazon em /dp/ASIN."""
    assert sources.canonical_url("https://WWW.Kabum.com.br/p/1?utm=x#a") == (
        "https://www.kabum.com.br/p/1"
    )
    assert sources.canonical_url("https://www.amazon.com.br/Mouse/dp/b0abc12345/ref=x?th=1") == (
        "https://www.amazon.com.br/dp/B0ABC12345"
    )


def test_title_from_url():
    """O nome do produto sai do próprio link quando ele traz o nome."""
    url = "https://www.loja.com.br/cooktop-de-inducao-5-bocas-dako/p/dk40/"
    assert sources.title_from_url(url) == "Cooktop de inducao 5 bocas dako"
    assert sources.title_from_url("https://www.loja.com.br/p/123") is None


def test_ensure_store_creates_once(session):
    """Loja nova é criada uma vez só, pelo domínio do site."""
    first = sources.ensure_store(session, "https://www.novaloja.com.br/p/1", name=" Nova Loja ")
    again = sources.ensure_store(session, "https://img.novaloja.com.br/x")
    assert first.id == again.id and first.name == "Nova Loja"
    assert first.adapter == "google_shopping"


def test_login_wall_of_mercado_livre_gives_back_the_product_link():
    """A tela de verificação do Mercado Livre devolve o link do produto."""
    wall = (
        "https://www.mercadolivre.com.br/gz/account-verification?go=https%3A%2F%2Fwww."
        "mercadolivre.com.br%2Fp%2FMLB70126958%3Fmatt_tool%3D1&tid=x#origin=share"
    )
    login = (
        "https://www.mercadolivre.com/jms/mlb/lgz/login?platform_id=ml&go=https%3A%2F%2Fwww."
        "mercadolivre.com.br%2Fp%2FMLB70126958"
    )
    product = "https://www.mercadolivre.com.br/p/MLB70126958"
    assert sources.unwrap_login_wall(wall) == product + "?matt_tool=1"
    assert sources.unwrap_login_wall(login) == product
    assert sources.unwrap_login_wall(product) == product


def test_login_wall_only_sends_to_the_same_store():
    """A tela de verificação só leva para a mesma loja."""
    other = (
        "https://www.mercadolivre.com.br/gz/account-verification?go=https%3A%2F%2Fevil.example%2F"
    )
    assert sources.unwrap_login_wall(other) == other
    elsewhere = "https://www.loja.com.br/login?go=https%3A%2F%2Fwww.mercadolivre.com.br%2Fp%2FMLB1"
    assert sources.unwrap_login_wall(elsewhere) == elsewhere
