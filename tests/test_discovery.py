"""Descoberta: lojas que bloqueiam leitura usam o preço da busca (Google Shopping)."""

from decimal import Decimal

import pytest
from sqlmodel import select

from app.models import MatchStatus, Offer, PriceSnapshot, ProductLink, Store
from app.services import discovery
from app.sources import page_readable
from app.sources.base import Candidate, ProductData
from helpers import make_product, store

TITLE = "Cooktop 4 Bocas de Inducao Electrolux Experience IE60P"
MAGALU = "https://www.magazineluiza.com.br/cooktop-electrolux-ie60p/p/eh1/"
KABUM = "https://www.kabum.com.br/produto/1/cooktop-electrolux-ie60p"


@pytest.fixture
def found(monkeypatch):
    """Fonte de busca falsa: devolve os candidatos postos nesta lista."""
    results = []
    monkeypatch.setattr(discovery, "SOURCES", {"serpapi": lambda session, query: list(results)})
    return results


@pytest.fixture
def pages(monkeypatch):
    calls = []

    def load(url, adapter):
        calls.append(url)
        return ProductData(
            title=TITLE, url=url, store_domain="kabum.com.br", price_cash=Decimal("1890.00")
        )

    monkeypatch.setattr(discovery, "load_product", load)
    return calls


def cand(url, price, domain, **fields):
    return Candidate(
        title=TITLE, price=Decimal(price), store_domain=domain, url=url, source="serpapi", **fields
    )


def offer_at(session, url):
    return session.exec(select(Offer).where(Offer.url == url)).one()


def test_blocked_store_uses_search_price(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found += [cand(MAGALU, "1999.00", "magazineluiza.com.br"), cand(KABUM, "1950", "kabum.com.br")]
    discovery.discover(session, product.id)

    magalu = offer_at(session, MAGALU)
    assert (magalu.price_source, magalu.last_price, magalu.last_error) == (
        "serpapi", Decimal("1999.00"), None,
    )  # fmt: skip
    kabum = offer_at(session, KABUM)
    assert (kabum.price_source, kabum.last_price) == ("page", Decimal("1890.00"))
    assert pages == [KABUM]  # a página da Magalu nunca é aberta


def test_confirmed_blocked_offer_gets_new_price_weekly(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found += [cand(MAGALU, "1999.00", "magazineluiza.com.br"), cand(KABUM, "1950", "kabum.com.br")]
    discovery.discover(session, product.id)
    for url in (MAGALU, KABUM):
        offer_at(session, url).match_status = MatchStatus.confirmed
    session.commit()

    found[:] = [
        cand(MAGALU, "1799.00", "magazineluiza.com.br"),
        cand(KABUM, "1950", "kabum.com.br"),
    ]
    pages.clear()
    discovery.discover(session, product.id)
    magalu = offer_at(session, MAGALU)
    assert magalu.last_price == Decimal("1799.00")
    assert (
        len(session.exec(select(PriceSnapshot).where(PriceSnapshot.offer_id == magalu.id)).all())
        == 2
    )
    assert pages == []  # Kabum confirmada é lida pelo monitor de 6h, não aqui


def test_installment_price_and_google_range_from_search(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    typical = (Decimal("2564"), Decimal("2799"))
    found += [
        cand(MAGALU, "2369.05", "magazineluiza.com.br", price_card=Decimal("2599.00"),
             typical_prices=typical),
    ]  # fmt: skip
    discovery.discover(session, product.id)
    magalu = offer_at(session, MAGALU)
    assert magalu.last_price == Decimal("2599.00")  # parcelado, não o à vista
    assert (product.typical_price_low, product.typical_price_high) == typical


def test_google_range_of_another_product_is_ignored(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    other = Candidate(
        title="Cooktop a Gás Continental 5 Bocas KC5GP", price=Decimal("900"),
        store_domain="magazineluiza.com.br", url=MAGALU, source="serpapi",
        typical_prices=(Decimal("800"), Decimal("1000")),
    )  # fmt: skip
    found.append(other)
    discovery.discover(session, product.id)
    assert product.typical_price_low is None


def test_only_some_stores_block_reading(session):
    adapters = {
        s.slug: s.adapter
        for s in (
            store(session, x) for x in ("magalu", "casasbahia", "kabum", "amazon", "mercadolivre")
        )
    }
    readable = {slug: page_readable(adapter) for slug, adapter in adapters.items()}
    assert readable == {
        "magalu": False, "casasbahia": False, "kabum": True, "amazon": True,
        "mercadolivre": False,  # sem credenciais da API
    }  # fmt: skip


MIDEA_SITE = "Forno Elétrico de Embutir 80L Touch Smart com Air fryer Midea - 220v"


def add_link(session, product, title=MIDEA_SITE):
    session.add(
        ProductLink(product_id=product.id, url="https://www.midea.com.br/forno/p", title=title,
                    brand=product.brand)
    )  # fmt: skip
    session.commit()


def test_links_make_one_search_with_the_common_name(session, monkeypatch, pages):
    """Os nomes da Amazon e do site da Midea viram uma busca só, com o que têm em comum."""
    product = make_product(
        session, title="Forno de Elétrico de Embutir Midea Touch Smart 80 Litros TSI80P2",
        brand="Midea",
    )  # fmt: skip
    add_link(session, product)
    magalu = "https://www.magazineluiza.com.br/forno-midea-airfryer/p/1/"
    found = Candidate(
        title="Forno Elétrico de Embutir 80L Touch Smart com Air fryer Midea 220v",
        price=Decimal("3499.80"), store_domain="magazineluiza.com.br", url=magalu,
        source="serpapi",
    )  # fmt: skip
    queries = []

    def search(session, query):
        queries.append(query)
        return [found]

    monkeypatch.setattr(discovery, "SOURCES", {"serpapi": search})
    discovery.discover(session, product.id)
    assert queries == ["forno eletrico embutir midea touch smart 80l"]
    assert offer_at(session, magalu).match_status == MatchStatus.auto


def test_names_with_little_in_common_are_searched_one_by_one(session):
    product = make_product(session, title="Cooktop Midea Even Pro 4 Bocas", brand="Midea")
    add_link(session, product, title="Placa de Indução Midea Built In Preta")
    queries = discovery.search_queries(discovery.names(session, product))
    assert len(queries) == 2  # em comum só "midea": a busca ficaria genérica


def test_common_name_keeps_the_brand(session):
    product = make_product(session, title="Forno Elétrico Embutir 80L Touch Smart", brand="Midea")
    add_link(session, product, title="Forno Elétrico de Embutir 80 Litros Touch Smart Grill")
    queries = discovery.search_queries(discovery.names(session, product))
    assert queries == ["midea forno eletrico embutir 80l touch smart"]


def test_offer_counts_if_it_matches_any_name(session):
    product = make_product(session, title="Cafeteira Expresso Oster PrimaLatte", brand="Oster")
    add_link(session, product, title="Forno Elétrico de Embutir 80L Touch Smart Midea")
    candidate = Candidate(
        title="Forno Elétrico de Embutir 80L Touch Smart Midea", price=None, store_domain="",
        url="",
    )  # fmt: skip
    variants = discovery.names(session, product)
    assert discovery.match(product, candidate).status == "rejected"
    assert discovery.best_match(variants, candidate).status != "rejected"


def test_same_name_twice_is_searched_once(session, monkeypatch, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    add_link(session, product, title="Outro título qualquer")  # marca+modelo: mesma busca
    session.exec(select(ProductLink)).one().model = "IE60P"
    session.commit()
    queries = []
    monkeypatch.setattr(discovery, "SOURCES", {"serpapi": lambda s, q: queries.append(q) or []})
    discovery.discover(session, product.id)
    assert queries == ["Electrolux IE60P"]


def test_saved_offer_that_no_longer_matches_is_rejected(session, found, pages):
    product = make_product(session, title="Forno Elétrico de Embutir 80L Midea", brand="Midea")
    url = "https://www.magazineluiza.com.br/forno-68l/p/2/"
    session.add(Offer(product_id=product.id, store_id=store(session, "magalu").id, url=url,
                      title="Forno 68L", match_status=MatchStatus.auto))  # fmt: skip
    session.commit()
    found.append(cand(url, "1098.99", "magazineluiza.com.br"))
    found[-1].title = "Forno Elétrico de Embutir 68L Midea, 220V"
    discovery.discover(session, product.id)
    assert offer_at(session, url).match_status == MatchStatus.rejected


def test_unknown_store_from_search_is_added(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    url = "https://www.precolandia.com.br/cooktop-electrolux-ie60p/p"
    found.append(cand(url, "2319.00", "precolandia.com.br", seller_name="Preçolandia"))
    discovery.discover(session, product.id)
    offer = offer_at(session, url)
    site = session.get(Store, offer.store_id)
    assert (site.name, site.domain, site.adapter) == (
        "Preçolandia", "precolandia.com.br", "google_shopping",
    )  # fmt: skip
    assert offer.last_price == Decimal("2319.00") and pages == []  # o site não é aberto


def test_blocked_store_is_not_consulted(session, found, pages):
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    kabum = store(session, "kabum")
    kabum.enabled = False
    session.commit()
    found.append(cand(KABUM, "1950", "kabum.com.br"))
    discovery.discover(session, product.id)
    assert session.exec(select(Offer)).all() == [] and pages == []
