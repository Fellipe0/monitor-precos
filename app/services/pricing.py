"""Valor médio: a média de todos os preços achados, que dispara os alertas.

Cada dia vale um ponto: a média das lojas naquele dia (o preço de cada loja vale até a próxima
leitura, então a loja lida a cada 6h não pesa mais que a lida uma vez por semana). O valor
médio é a média desses dias, com a faixa "O preço normalmente é de X–Y" do Google entrando
como mais um dia: ela é o ponto de partida e perde peso conforme os dias passam.
"""

import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app.models import (
    VALID_MATCH,
    Condition,
    Offer,
    PriceSnapshot,
    Product,
    Store,
    utcnow,
)
from app.money import CENTS


def latest_snapshot(session: Session, offer_id: int) -> PriceSnapshot | None:
    return session.exec(
        select(PriceSnapshot)
        .where(PriceSnapshot.offer_id == offer_id)
        .order_by(col(PriceSnapshot.captured_at).desc(), col(PriceSnapshot.id).desc())
    ).first()


def valid_offers(session: Session, product_id: int) -> list[Offer]:
    """Ofertas que contam: mesmo produto, ativas, novas e de loja fora da lista negra."""
    return list(
        session.exec(
            select(Offer)
            .join(Store, col(Store.id) == Offer.store_id)
            .where(
                Offer.product_id == product_id,
                col(Offer.match_status).in_(VALID_MATCH),
                Offer.is_active,
                Offer.condition == Condition.new,
                Store.enabled,
            )
        ).all()
    )


def remove_outliers(prices: list[Decimal]) -> list[Decimal]:
    """Tira anúncio que não é o produto (acessório, peça): menos da metade ou mais do dobro da
    mediana, com 3 preços ou mais. Uma oferta boa de verdade (ex.: 15% abaixo) fica."""
    if len(prices) < 3:
        return prices
    median = statistics.median(prices)
    return [p for p in prices if median / 2 <= p <= median * 2]


def _mean(values: list[Decimal]) -> Decimal:
    return sum(values) / len(values)


@dataclass
class Day:
    """Um dia do histórico (datas em UTC): o preço que valia em cada oferta no fim do dia, a
    média das lojas naquele dia e o valor médio acumulado até ali."""

    day: date
    prices: dict[int, Decimal]  # offer_id → preço (só em estoque)
    stores_mean: Decimal
    reference: Decimal


def google_seed(product: Product) -> Decimal | None:
    """Meio da faixa "O preço normalmente é de X–Y" do Google: o primeiro dia do valor médio."""
    if product.typical_price_low is None or product.typical_price_high is None:
        return None
    return (product.typical_price_low + product.typical_price_high) / 2


def daily_history(session: Session, product_id: int, today: date | None = None) -> list[Day]:
    product = session.get(Product, product_id)
    if product is None:
        return []
    seed = google_seed(product)
    total, count = (seed, 1) if seed is not None else (Decimal(0), 0)

    offer_ids = [o.id for o in valid_offers(session, product_id)]
    snapshots = session.exec(
        select(PriceSnapshot)
        .where(col(PriceSnapshot.offer_id).in_(offer_ids))
        .order_by(col(PriceSnapshot.captured_at), col(PriceSnapshot.id))
    ).all()
    by_day: dict[date, dict[int, Decimal | None]] = {}
    for snapshot in snapshots:  # a última leitura do dia vale; None = sem estoque
        by_day.setdefault(snapshot.captured_at.date(), {})[snapshot.offer_id] = (
            snapshot.price if snapshot.in_stock else None
        )
    history: list[Day] = []
    if not by_day:
        return history
    day, last = min(by_day), max(max(by_day), today or utcnow().date())
    current: dict[int, Decimal] = {}
    while day <= last:
        for offer_id, price in by_day.get(day, {}).items():
            if price is None:
                current.pop(offer_id, None)
            else:
                current[offer_id] = price
        if current:
            mean = _mean(remove_outliers(list(current.values())))
            total, count = total + mean, count + 1
            history.append(
                Day(day, dict(current), mean.quantize(CENTS), (total / count).quantize(CENTS))
            )
        day += timedelta(days=1)
    return history


def compute_reference(
    session: Session, product_id: int, today: date | None = None
) -> Decimal | None:
    history = daily_history(session, product_id, today)
    if history:
        return history[-1].reference
    product = session.get(Product, product_id)
    seed = google_seed(product) if product else None
    return seed.quantize(CENTS) if seed is not None else None


def update_reference(session: Session, product_id: int) -> Decimal | None:
    product = session.get(Product, product_id)
    if product is None:
        return None
    product.reference_price = compute_reference(session, product_id)
    product.reference_updated_at = utcnow()
    session.add(product)
    session.commit()
    return product.reference_price
