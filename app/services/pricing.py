"""Preço de referência: a "média" que dispara os alertas (mediana, sem valores fora da curva)."""

import statistics
from datetime import datetime, timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app.models import (
    VALID_MATCH,
    Condition,
    Offer,
    PriceSnapshot,
    Product,
    utcnow,
)
from app.money import CENTS

CURRENT_WINDOW = timedelta(days=7)
HISTORY_WINDOW = timedelta(days=30)


def latest_snapshot(session: Session, offer_id: int) -> PriceSnapshot | None:
    return session.exec(
        select(PriceSnapshot)
        .where(PriceSnapshot.offer_id == offer_id)
        .order_by(col(PriceSnapshot.captured_at).desc(), col(PriceSnapshot.id).desc())
    ).first()


def valid_offers(session: Session, product_id: int) -> list[Offer]:
    return list(
        session.exec(
            select(Offer).where(
                Offer.product_id == product_id,
                col(Offer.match_status).in_(VALID_MATCH),
                Offer.is_active,
                Offer.condition == Condition.new,
            )
        ).all()
    )


def remove_outliers(prices: list[Decimal]) -> list[Decimal]:
    """Tira o que fica fora de Q1−1.5·IQR … Q3+1.5·IQR (só com 4 preços ou mais)."""
    if len(prices) < 4:
        return prices
    q1, _, q3 = statistics.quantiles(prices, n=4, method="inclusive")
    iqr = q3 - q1
    low, high = q1 - Decimal("1.5") * iqr, q3 + Decimal("1.5") * iqr
    return [p for p in prices if low <= p <= high]


def compute_reference(
    session: Session, product_id: int, now: datetime | None = None
) -> Decimal | None:
    now = now or utcnow()
    offers = valid_offers(session, product_id)
    current = []
    for offer in offers:
        if offer.last_checked_at is None or offer.last_checked_at < now - CURRENT_WINDOW:
            continue
        snapshot = latest_snapshot(session, offer.id)
        if snapshot and snapshot.in_stock:
            current.append(snapshot.price_cash)
    current = remove_outliers(current)
    if len(current) >= 3:
        return statistics.median(current).quantize(CENTS)

    history = session.exec(
        select(PriceSnapshot.price_cash).where(
            col(PriceSnapshot.offer_id).in_([o.id for o in offers]),
            PriceSnapshot.in_stock,
            PriceSnapshot.captured_at >= now - HISTORY_WINDOW,
        )
    ).all()
    if not history:
        return None
    return statistics.median(history).quantize(CENTS)


def update_reference(session: Session, product_id: int) -> Decimal | None:
    product = session.get(Product, product_id)
    if product is None:
        return None
    product.reference_price = compute_reference(session, product_id)
    product.reference_updated_at = utcnow()
    session.add(product)
    session.commit()
    return product.reference_price
