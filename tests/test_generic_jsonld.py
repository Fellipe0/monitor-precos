from decimal import Decimal

import pytest

from app.db import STORES
from app.sources import domain_matches, get_adapter
from app.sources.base import ParseError
from app.sources.generic_jsonld import parse
from helpers import FIXTURES, html


def test_multiple_offers_take_lowest_new_price():
    data = parse(html("multi_offer_pix.html"), "https://www.kabum.com.br/produto/1")
    assert data.title.startswith("Placa de Vídeo Gigabyte GeForce RTX 4060")
    assert data.price_cash == Decimal("1899.99")
    assert data.price_card == Decimal("2235.28")
    assert data.brand == "Gigabyte"
    assert data.gtin == "4719331312632"
    assert data.image_url == "https://images.example.com/rtx4060-1.jpg"
    assert data.in_stock and data.condition == "new"
    assert data.seller_name == "Loja Exemplo"
    assert data.store_domain == "kabum.com.br"


def test_graph_with_aggregate_offer():
    data = parse(html("graph_aggregate.html"), "https://www.magazineluiza.com.br/x/p/1/")
    assert data.price_cash == Decimal("349.90")
    assert data.brand == "Mondial"
    assert data.gtin == "7899882308155"
    assert data.image_url == "https://images.example.com/airfryer.jpg"


def test_microdata_out_of_stock():
    data = parse(html("microdata_out_of_stock.html"), "https://www.casasbahia.com.br/m/p/2")
    assert data.title == "Mouse Gamer Logitech G203 Lightsync RGB Preto"
    assert data.price_cash == Decimal("149.90")
    assert data.in_stock is False


def test_opengraph_fallback_with_brazilian_price():
    data = parse(html("opengraph_only.html"), "https://www.amazon.com.br/dp/B0")
    assert data.title == "Cafeteira Expresso Oster PrimaLatte 110V"
    assert data.price_cash == Decimal("1099.00")


def test_used_product_has_no_new_price():
    data = parse(html("used_only.html"), "https://www.mercadolivre.com.br/p/MLB1")
    assert data.condition == "used"
    assert data.price_cash is None


def test_page_without_product_raises():
    with pytest.raises(ParseError):
        parse(html("no_product.html"), "https://www.kabum.com.br/")


REAL_PAGES = sorted((FIXTURES / "html" / "real").glob("*.html"))


@pytest.mark.parametrize("page", REAL_PAGES, ids=lambda p: p.stem)
def test_real_store_pages(page):
    """Páginas reais salvas por scripts/refresh_fixtures.py: precisam dar nome e preço."""
    domain = page.stem.split("__")[0]
    adapter = next((a for _, _, d, a in STORES if domain_matches(domain, d)), "generic_jsonld")
    data = get_adapter(adapter).parse(page.read_text(encoding="utf-8"), f"https://{domain}/")
    assert data.title
    assert data.price_cash is not None and data.price_cash > 0


@pytest.mark.parametrize(
    ("byline", "brand"),
    [
        ("Visite a loja Electrolux", "Electrolux"),
        ("Visite a loja da Samsung", "Samsung"),
        ("Marca: Logitech G", "Logitech G"),
        ("", None),
    ],
)
def test_amazon_brand_from_byline(byline, brand):
    from app.sources.stores.amazon import brand_from_byline

    assert brand_from_byline(byline) == brand


def page(json_ld: str, body: str = "") -> str:
    return (
        f'<html><head><script type="application/ld+json">{json_ld}</script></head>'
        f"<body>{body}</body></html>"
    )


def test_refurbished_offer_is_not_new():
    data = parse(
        page(
            '{"@context": "https://schema.org", "@type": "Product", "name": "Mouse", '
            '"offers": {"@type": "Offer", "price": "50.00", '
            '"itemCondition": "https://schema.org/RefurbishedCondition"}}'
        ),
        "https://www.loja.com.br/p",
    )
    assert data.condition == "refurbished" and data.price_cash is None


def test_offers_without_type_and_price_specification():
    data = parse(
        page(
            '{"@context": "https://schema.org", "@type": "Product", "name": "Mouse", '
            '"offers": [{"priceSpecification": {"price": "79.90"}}]}'
        ),
        "https://www.loja.com.br/p",
    )
    assert data.price_cash == Decimal("79.90")


def test_title_from_h1_when_schema_has_no_name():
    data = parse(
        page(
            '{"@context": "https://schema.org", "@type": "Product", '
            '"offers": {"@type": "Offer", "price": "10.00"}}',
            "<h1>Mouse do título</h1>",
        ),
        "https://www.loja.com.br/p",
    )
    assert data.title == "Mouse do título"


def test_page_without_any_title_raises():
    with pytest.raises(ParseError, match="nome do produto"):
        parse(
            page(
                '{"@context": "https://schema.org", "@type": "Product", '
                '"offers": {"@type": "Offer", "price": "10.00"}}'
            ),
            "https://www.loja.com.br/p",
        )


def test_opengraph_price_completes_schema_without_price():
    html_text = (
        '<html prefix="og: http://ogp.me/ns# product: http://ogp.me/ns/product#"><head>'
        '<meta property="og:title" content="Mouse OG">'
        '<meta property="og:image" content="https://img/og.jpg">'
        '<meta property="product:price:amount" content="129,90">'
        '<meta property="product:price:currency" content="BRL">'
        '<script type="application/ld+json">'
        '{"@context": "https://schema.org", "@type": "Product", "name": "Mouse"}'
        "</script></head><body></body></html>"
    )
    data = parse(html_text, "https://www.loja.com.br/p")
    assert data.title == "Mouse"
    assert data.price_cash == Decimal("129.90")
    assert data.image_url == "https://img/og.jpg"
