"""Cadastro a partir de um link vindo do celular: o mesmo que colar o link no PC e clicar em
Monitorar, numa tacada só."""

from decimal import Decimal

import pytest
from sqlmodel import select

from app.models import MatchStatus, Offer, Product, ProductStatus
from app.services import adding, discovery
from app.services.preview import PreviewResult
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from helpers import make_product, store

URL = "https://www.kabum.com.br/produto/123/cooktop"


@pytest.fixture(autouse=True)
def links_resolve(monkeypatch):
    # Sem DNS nos testes: só o IP local (que o app recusa) passa pela checagem de verdade.
    real = adding.validate_url
    monkeypatch.setattr(
        adding, "validate_url", lambda url: real(url) if "127.0.0.1" in url else None
    )


@pytest.fixture(autouse=True)
def no_discovery(monkeypatch):
    started = []
    monkeypatch.setattr(discovery, "reserve", lambda product_id: started.append(product_id) or True)
    return started


def _page(session, monkeypatch, title="Cooktop 4 bocas", price="1899.90", **extra):
    data = ProductData(title=title, url=URL, store_domain="kabum.com.br",
                       price_cash=Decimal(price) if price else None, **extra)  # fmt: skip
    result = PreviewResult(data=data, store=store(session, "kabum"))
    monkeypatch.setattr(adding, "preview", lambda s, url: result)
    return result


def test_link_from_the_phone_becomes_a_monitored_product(session, monkeypatch, no_discovery):
    _page(session, monkeypatch)

    result = adding.add_from_link(session, URL)

    assert result.ok and result.product_id
    product = session.get(Product, result.product_id)
    assert product.title == "Cooktop 4 bocas"
    assert product.status == ProductStatus.monitoring
    offer = session.exec(select(Offer)).one()
    assert offer.match_status == MatchStatus.confirmed
    assert offer.last_price == Decimal("1899.90")
    assert no_discovery == [product.id]  # já começa a buscar as outras lojas


def test_page_without_name_asks_the_phone_for_it(session, monkeypatch):
    result = _page(session, monkeypatch, title="", price=None)
    result.price_from_search, result.needs_title = True, True

    asked = adding.add_from_link(session, URL)
    assert not asked.ok and asked.needs_title

    named = adding.add_from_link(session, URL, title="Lava-louças 14 serviços")
    assert named.ok
    assert session.get(Product, named.product_id).title == "Lava-louças 14 serviços"


def test_page_without_price_is_refused_with_the_reason(session, monkeypatch):
    _page(session, monkeypatch, price=None)

    result = adding.add_from_link(session, URL)

    assert not result.ok
    assert "preço" in result.error


def test_blocked_store_page_says_so(session, monkeypatch):
    def blocked(s, url):
        raise BlockedError("bloqueado")

    monkeypatch.setattr(adding, "preview", blocked)

    result = adding.add_from_link(session, URL)

    assert not result.ok and "bloqueou" in result.error


def test_invalid_link_is_refused(session):
    result = adding.add_from_link(session, "http://127.0.0.1:8765/health")

    assert not result.ok and "Link inválido" in result.error


def test_full_list_is_refused_like_on_the_pc(session, monkeypatch):
    _page(session, monkeypatch)
    monkeypatch.setattr(adding.products, "max_monitoring", lambda s: 1)
    make_product(session)

    result = adding.add_from_link(session, URL)

    assert not result.ok and "máximo" in result.error


def test_same_link_twice_does_not_duplicate(session, monkeypatch):
    _page(session, monkeypatch)
    first = adding.add_from_link(session, URL)

    again = adding.add_from_link(session, URL + "?utm_source=app")

    assert again.ok and again.product_id == first.product_id
    assert again.already
    assert len(session.exec(select(Product)).all()) == 1


def test_product_from_a_readable_page_makes_a_store_found_by_search_readable(session):
    from app.sources import ensure_store

    url = "https://www.leroymerlin.com.br/cooktop-dako-select_1572266843"
    leroy = ensure_store(session, url, "Leroy Merlin")
    data = ProductData(title="Cooktop Dako Select", url=url, store_domain="leroymerlin.com.br",
                       price_cash=Decimal("2499.00"))  # fmt: skip
    adding.create(session, data, price_from_search=False)
    assert leroy.adapter == "generic_jsonld"


def test_product_from_a_store_that_blocks_keeps_the_price_from_search(session):
    url = "https://www.magazineluiza.com.br/cooktop-dako-select/p/dk40ahc5j6/"
    data = ProductData(title="Cooktop Dako Select", url=url, store_domain="magazineluiza.com.br")
    adding.create(session, data, price_from_search=True)
    assert store(session, "magalu").adapter == "google_shopping"
