"""Amazon: a página de produto não tem schema.org Product, então o HTML é lido direto."""

import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.money import parse_price
from app.sources import domain_of
from app.sources.base import ParseError, ProductData

PRICE_INPUTS = (
    "input[name='items[0.base][customerVisiblePrice][amount]']",
    "#twister-plus-price-data-price",
)
PRICE_TEXT = (
    "#corePrice_feature_div .a-offscreen",
    "#corePriceDisplay_desktop_feature_div .a-offscreen",
    "#tp_price_block_total_price_ww .a-offscreen",
)
OUT_OF_STOCK = ("indisponível", "não disponível", "fora de estoque", "currently unavailable")


def _text(tree: HTMLParser, selector: str) -> str:
    """Texto do primeiro elemento que casa com o seletor.

    Args:
        tree: HTML já lido.
        selector: Seletor CSS.

    Returns:
        O texto sem espaços nas pontas, ou "" se não houver elemento.
    """
    node = tree.css_first(selector)
    return node.text(strip=True) if node else ""


def brand_from_byline(byline: str) -> str | None:
    """Tira a marca da linha "Marca: X" ou "Visite a loja (da) X".

    Args:
        byline: Texto da linha da marca na página da Amazon.

    Returns:
        A marca, ou None se a linha estiver vazia.
    """
    brand = re.sub(r"^(Marca:\s*|Visite a loja\s+(d[aeo]s?\s+)?)", "", byline, flags=re.I)
    return brand.strip() or None


def parse(html: str, url: str) -> ProductData:
    """Lê a página de produto da Amazon, que não tem schema.org Product.

    Args:
        html: HTML da página.
        url: Endereço da página.

    Returns:
        Os dados do produto. Sem preço, o produto conta como fora de estoque.

    Raises:
        ParseError: A página não tem o nome do produto (layout mudou ou bloqueio).
    """
    tree = HTMLParser(html)
    title = _text(tree, "#productTitle")
    if not title:
        raise ParseError("Página da Amazon sem o nome do produto (layout mudou ou bloqueio).")

    price = None
    for selector in PRICE_INPUTS:  # valores em formato de máquina ("289.0")
        node = tree.css_first(selector)
        price = parse_price(node.attributes.get("value")) if node else None
        if price:
            break
    for selector in PRICE_TEXT if price is None else ():
        price = parse_price(_text(tree, selector))  # texto BR ("R$ 289,00")
        if price:
            break

    availability = _text(tree, "#availability").lower()
    in_stock = price is not None and not any(word in availability for word in OUT_OF_STOCK)
    brand = brand_from_byline(_text(tree, "#bylineInfo"))
    image = tree.css_first("#landingImage")
    seller = _text(tree, "#sellerProfileTriggerId") or None
    return ProductData(
        title=title,
        url=url,
        store_domain=domain_of(url),
        brand=brand,
        image_url=(image.attributes.get("data-old-hires") or image.attributes.get("src"))
        if image
        else None,
        price_cash=price,
        in_stock=in_stock,
        condition="refurbished" if "renovado" in title.lower() else "new",
        seller_name=seller,
    )
