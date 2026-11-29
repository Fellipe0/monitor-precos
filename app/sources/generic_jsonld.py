"""Leitor genérico: dados estruturados schema.org Product/Offer (JSON-LD, microdata, OpenGraph).

Resolve a maioria das lojas; só ganha módulo próprio em sources/stores a loja em que falhar.
"""

import re
from decimal import Decimal
from typing import Any

import extruct
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.money import parse_price
from app.sources import domain_of
from app.sources.base import ParseError, ProductData

PRODUCT_TYPES = {"product", "productgroup", "individualproduct", "productmodel"}
OUT_OF_STOCK = ("outofstock", "soldout", "discontinued", "preorder", "presale")
GTIN_KEYS = ("gtin13", "gtin", "gtin12", "gtin14", "gtin8", "ean", "isbn")


def _types(item: dict) -> set[str]:
    value = item.get("@type") or []
    values = value if isinstance(value, list) else [value]
    return {str(v).rsplit("/", 1)[-1].lower() for v in values}


def _walk(node: Any):
    """Todos os dicts aninhados (JSON-LD usa @graph, listas e objetos dentro de objetos)."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _first(value: Any) -> Any:
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _text(value: Any) -> str | None:
    value = _first(value)
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value") or value.get("url")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _condition(value: Any) -> str:
    text = (_text(value) or "").lower()
    if "used" in text or "usado" in text or "damaged" in text:
        return "used"
    if "refurbished" in text or "recondicionado" in text:
        return "refurbished"
    return "new"


def _offer_prices(offer: dict) -> list[Decimal]:
    prices = [parse_price(offer.get(key)) for key in ("price", "lowPrice")]
    for spec in _walk(offer.get("priceSpecification")):
        prices.append(parse_price(spec.get("price")))
    return [p for p in prices if p is not None]


def _image(value: Any) -> str | None:
    value = _first(value)
    if isinstance(value, dict):
        value = value.get("url") or value.get("contentUrl")
    return str(value).strip() or None if value else None


def _gtin(item: dict) -> str | None:
    for key in GTIN_KEYS:
        digits = re.sub(r"\D", "", _text(item.get(key)) or "")
        if digits:
            return digits
    return None


def _from_product(item: dict, url: str) -> ProductData:
    offers = [o for o in _walk(item.get("offers")) if _types(o) & {"offer", "aggregateoffer"}]
    if not offers:  # ofertas sem @type
        raw = item.get("offers")
        offers = [o for o in (raw if isinstance(raw, list) else [raw]) if isinstance(o, dict)]
    new_prices: list[Decimal] = []
    in_stock: bool | None = None
    seller = None
    condition = _condition(item.get("itemCondition"))
    for offer in offers:
        offer_condition = _condition(offer.get("itemCondition") or item.get("itemCondition"))
        available = (_text(offer.get("availability")) or "instock").lower().rsplit("/", 1)[-1]
        offer_in_stock = not any(word in available for word in OUT_OF_STOCK)
        in_stock = bool(in_stock) or offer_in_stock
        seller = seller or _text(offer.get("seller"))
        if offer_condition == "new":
            new_prices.extend(_offer_prices(offer))
        elif not new_prices:
            condition = offer_condition
    if new_prices:
        condition = "new"
    prices = sorted(set(new_prices))
    return ProductData(
        title=_text(item.get("name")) or "",
        url=url,
        store_domain=domain_of(url),
        brand=_text(item.get("brand")),
        model=_text(item.get("model")) or _text(item.get("mpn")),
        gtin=_gtin(item),
        image_url=_image(item.get("image")),
        price_cash=prices[0] if prices else None,
        price_card=prices[-1] if len(prices) > 1 else None,
        in_stock=True if in_stock is None else in_stock,
        condition=condition,
        seller_name=seller,
    )


def _from_opengraph(og: dict, url: str) -> ProductData:
    def get(*keys):
        return next((_text(og.get(k)) for k in keys if og.get(k)), None)

    availability = (get("product:availability", "og:availability") or "instock").lower()
    return ProductData(
        title=get("og:title") or "",
        url=url,
        store_domain=domain_of(url),
        brand=get("product:brand", "og:brand"),
        image_url=_image(og.get("og:image")),
        price_cash=parse_price(get("product:price:amount", "og:price:amount")),
        in_stock=not any(word in availability.replace(" ", "") for word in OUT_OF_STOCK),
        condition=_condition(get("product:condition")),
    )


def parse(html: str, url: str) -> ProductData:
    try:
        data = extruct.extract(
            html, base_url=url, syntaxes=["json-ld", "microdata", "opengraph"], uniform=True
        )
    except Exception as exc:  # extruct propaga erros de JSON/HTML malformado de várias libs
        raise ParseError(f"Não deu para ler os dados da página: {exc}") from exc

    candidates = [
        _from_product(item, url)
        for syntax in ("json-ld", "microdata")
        for item in _walk(data.get(syntax, []))
        if _types(item) & PRODUCT_TYPES
    ]
    # O Product com preço vence; empate fica com o que tem mais campos preenchidos.
    candidates.sort(key=lambda p: (p.price_cash is not None, bool(p.title), bool(p.gtin)))
    product = candidates[-1] if candidates else None

    og = next(iter(data.get("opengraph") or []), {})
    if product is None or product.price_cash is None:
        og_product = _from_opengraph(og, url) if og else None
        if og_product and og_product.price_cash is not None:
            product = og_product if product is None else _merge(product, og_product)
    if product is None:
        raise ParseError("A página não tem dados de produto (schema.org/OpenGraph).")
    if not product.title:
        h1 = HTMLParser(html).css_first("h1")
        product.title = (h1.text(strip=True) if h1 else "") or _text(og.get("og:title")) or ""
    if not product.title:
        raise ParseError("A página não informa o nome do produto.")
    return product


def _merge(main: ProductData, extra: ProductData) -> ProductData:
    for field in ("price_cash", "image_url", "brand"):
        if getattr(main, field) is None:
            setattr(main, field, getattr(extra, field))
    return main
