"""Valor médio: a média de todos os preços achados, que dispara os alertas.

Cada dia vale um ponto: a mediana das lojas naquele dia, que uma loja cara demais não puxa (o
preço de cada loja vale até a próxima leitura, então a loja lida a cada 6h não pesa mais que a
lida uma vez por semana). O valor médio é a média desses dias, com a faixa "O preço
normalmente é de X–Y" do Google entrando como mais um dia: ela é o ponto de partida e perde
peso conforme os dias passam.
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
from app.services.matching import pack_size

# Preço sem leitura há mais que isso sai do valor médio: a loja sumiu da busca ou a página não
# lê mais. A busca semanal reabre as lojas a cada 2 semanas.
STALE_DAYS = 21


def latest_snapshot(session: Session, offer_id: int) -> PriceSnapshot | None:
    return session.exec(
        select(PriceSnapshot)
        .where(PriceSnapshot.offer_id == offer_id)
        .order_by(col(PriceSnapshot.captured_at).desc(), col(PriceSnapshot.id).desc())
    ).first()


def units(title: str | None) -> int:
    """Unidades do anúncio para o preço; kit/pack sem número conta como 1."""
    return pack_size(title) or 1


def unit_price(title: str, price: Decimal | None) -> Decimal | None:
    """Preço por unidade: o pack de 3 vale preço ÷ 3. Assim pack e unidade se comparam (menor
    preço, valor médio, alerta), também quando o próprio produto é um pack."""
    count = units(title)
    if price is None or count == 1:
        return price
    return (price / count).quantize(CENTS)


def pack_note(title: str) -> int | None:
    """Quantas unidades o anúncio obriga a comprar (0 = kit sem quantidade); None se é unidade."""
    count = pack_size(title)
    return None if count == 1 else count


def allowed(product: Product, title: str) -> bool:
    """Com "Aceitar packs" desmarcado, a busca só traz anúncio de 1 unidade (pack já salvo
    continua sendo monitorado)."""
    return product.allow_packs or pack_size(title) == 1


def valid_offers(session: Session, product_id: int) -> list[Offer]:
    """Ofertas que contam: mesmo produto, ativas, novas, de loja fora da lista negra. Pack
    conta pelo preço por unidade, com "Aceitar packs" marcado ou não."""
    return session.exec(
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


def unit_prices(session: Session, product_id: int) -> dict[int, Decimal]:
    """Último preço por unidade de cada oferta que conta (offer_id → preço)."""
    return {
        o.id: unit_price(o.title, o.last_price)
        for o in valid_offers(session, product_id)
        if o.last_price is not None
    }


def likely_kit(offer: Offer, prices: dict[int, Decimal]) -> int | None:
    """Kit sem a quantidade no nome: o preço é de 2 a 4 unidades pela mediana das outras lojas
    (precisa de 3 ou mais). Devolve o número de unidades provável."""
    others = [p for offer_id, p in prices.items() if offer_id != offer.id]
    if offer.last_price is None or len(others) < 3 or pack_size(offer.title) != 1:
        return None  # pack_size ≠ 1: o nome já diz a quantidade
    ratio = offer.last_price / statistics.median(others)
    if not Decimal("1.5") <= ratio <= Decimal("4.2"):
        return None
    return min(4, max(2, round(ratio / Decimal("0.9"))))  # kit sai ~10% mais barato por unidade


def too_cheap(offer: Offer, prices: dict[int, Decimal]) -> Decimal | None:
    """Preço por unidade abaixo da metade da mediana das outras lojas (precisa de 2 ou mais):
    quase sempre é outro produto (versão menor, acessório, peça) com nome parecido. Devolve
    a mediana das outras lojas."""
    others = [p for offer_id, p in prices.items() if offer_id != offer.id]
    price = unit_price(offer.title, offer.last_price)
    if price is None or len(others) < 2:
        return None
    median = statistics.median(others)
    return median if price < median / 2 else None


def remove_outliers(prices: list[Decimal]) -> list[Decimal]:
    """Tira anúncio que não é o produto (acessório, peça): menos da metade ou mais do dobro da
    mediana, com 3 preços ou mais. Uma oferta boa de verdade (ex.: 15% abaixo) fica."""
    if len(prices) < 3:
        return prices
    median = statistics.median(prices)
    return [p for p in prices if median / 2 <= p <= median * 2]


@dataclass
class Day:
    """Um dia do histórico (datas em UTC): o preço que valia em cada oferta no fim do dia, a
    mediana das lojas naquele dia e o valor médio acumulado até ali."""

    day: date
    prices: dict[int, Decimal]  # offer_id → preço (só em estoque)
    stores_median: Decimal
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

    offers = {o.id: o for o in valid_offers(session, product_id)}
    snapshots = session.exec(
        select(PriceSnapshot)
        .where(col(PriceSnapshot.offer_id).in_(list(offers)))
        .order_by(col(PriceSnapshot.captured_at), col(PriceSnapshot.id))
    ).all()
    by_day: dict[date, dict[int, Decimal | None]] = {}
    for snapshot in snapshots:  # a última leitura do dia vale; None = sem estoque
        title = offers[snapshot.offer_id].title
        by_day.setdefault(snapshot.captured_at.date(), {})[snapshot.offer_id] = (
            unit_price(title, snapshot.price) if snapshot.in_stock else None
        )
    history: list[Day] = []
    if not by_day:
        return history
    day, last = min(by_day), max(max(by_day), today or utcnow().date())
    current: dict[int, Decimal] = {}
    read_on: dict[int, date] = {}
    while day <= last:
        for offer_id, price in by_day.get(day, {}).items():
            read_on[offer_id] = day
            if price is None:
                current.pop(offer_id, None)
            else:
                current[offer_id] = price
        for offer_id in [o for o in current if (day - read_on[o]).days > STALE_DAYS]:
            del current[offer_id]
        if current:
            median = statistics.median(remove_outliers(list(current.values())))
            total, count = total + median, count + 1
            history.append(
                Day(day, dict(current), median.quantize(CENTS), (total / count).quantize(CENTS))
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
