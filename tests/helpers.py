"""Atalhos para montar dados de teste."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlmodel import Session, select

from app.models import MatchStatus, Offer, PriceSnapshot, Product, Store, utcnow

FIXTURES = Path(__file__).parent / "fixtures"


def store(session: Session, slug: str) -> Store:
    return session.exec(select(Store).where(Store.slug == slug)).one()


def make_product(session: Session, **fields) -> Product:
    product = Product(
        **{"title": "Produto Teste", "source_url": "https://www.kabum.com.br/p/1", **fields}
    )
    session.add(product)
    session.commit()
    return product


def make_offer(
    session: Session,
    product: Product,
    slug: str = "kabum",
    price: str | None = "100.00",
    in_stock: bool = True,
    checked_at: datetime | None = None,
    status: MatchStatus = MatchStatus.auto,
    url: str | None = None,
    **fields,
) -> Offer:
    checked_at = checked_at or utcnow()
    offer = Offer(
        product_id=product.id,
        store_id=store(session, slug).id,
        url=url or f"https://www.{store(session, slug).domain}/item/{slug}-{utcnow().timestamp()}",
        title=fields.pop("title", product.title),
        match_status=status,
        last_price=Decimal(price) if price else None,
        last_checked_at=checked_at if price else None,
        **fields,
    )
    session.add(offer)
    session.commit()
    if price:
        snapshot(session, offer, price, in_stock=in_stock, at=checked_at)
    return offer


def snapshot(
    session,
    offer,
    price: str,
    in_stock: bool = True,
    at: datetime | None = None,
    card: str | None = None,
):
    snap = PriceSnapshot(
        offer_id=offer.id,
        price_cash=Decimal(price),
        price_card=Decimal(card) if card else None,
        in_stock=in_stock,
        captured_at=at or utcnow(),
    )
    session.add(snap)
    session.commit()
    return snap


def html(name: str) -> str:
    return (FIXTURES / "html" / name).read_text(encoding="utf-8")
