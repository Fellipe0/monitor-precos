"""Valor médio: a média de todos os preços achados, que dispara os alertas.

Cada dia vale um ponto: a mediana das lojas naquele dia, que uma loja cara demais não
puxa (o preço de cada loja vale até a próxima leitura, então a loja lida a cada 6h não
pesa mais que a lida uma vez por semana). O valor médio é a média desses dias, com a
faixa "O preço normalmente é de X–Y" do Google entrando como mais um dia: ela é o ponto
de partida e perde peso conforme os dias passam.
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
    """Leitura mais recente da oferta.

    Args:
        session: Sessão do banco.
        offer_id: Id da oferta.

    Returns:
        A leitura, ou None se a oferta nunca foi lida.
    """
    return session.exec(
        select(PriceSnapshot)
        .where(PriceSnapshot.offer_id == offer_id)
        .order_by(col(PriceSnapshot.captured_at).desc(), col(PriceSnapshot.id).desc())
    ).first()


def units(title: str | None) -> int:
    """Unidades do anúncio para o preço; kit/pack sem número conta como 1.

    Args:
        title: Nome do anúncio.

    Returns:
        O número de unidades.
    """
    return pack_size(title) or 1


def unit_price(title: str, price: Decimal | None) -> Decimal | None:
    """Preço por unidade: o pack de 3 vale preço ÷ 3.

    Assim pack e unidade se comparam (menor preço, valor médio, alerta), também quando o
    próprio produto é um pack.

    Args:
        title: Nome do anúncio.
        price: Preço total do anúncio.

    Returns:
        O preço por unidade, ou None sem preço.
    """
    count = units(title)
    if price is None or count == 1:
        return price
    return (price / count).quantize(CENTS)


def pack_note(title: str) -> int | None:
    """Quantas unidades o anúncio obriga a comprar.

    Args:
        title: Nome do anúncio.

    Returns:
        O número de unidades (0 = kit sem quantidade), ou None se é unidade.
    """
    count = pack_size(title)
    return None if count == 1 else count


def allowed(product: Product, title: str) -> bool:
    """Diz se o anúncio pode entrar pela busca.

    Com "Aceitar packs" desmarcado, a busca só traz anúncio de 1 unidade (pack já salvo
    continua sendo monitorado).

    Args:
        product: Produto.
        title: Nome do anúncio.

    Returns:
        True se o anúncio pode entrar.
    """
    return product.allow_packs or pack_size(title) == 1


def valid_offers(session: Session, product_id: int) -> list[Offer]:
    """Ofertas que contam: mesmo produto, ativas, novas, de loja liberada.

    Pack conta pelo preço por unidade, com "Aceitar packs" marcado ou não.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.

    Returns:
        As ofertas.
    """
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
    """Último preço por unidade de cada oferta que conta.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.

    Returns:
        {id da oferta: preço por unidade}, só das ofertas com preço.
    """
    return {
        o.id: unit_price(o.title, o.last_price)
        for o in valid_offers(session, product_id)
        if o.last_price is not None
    }


def likely_kit(offer: Offer, prices: dict[int, Decimal]) -> int | None:
    """Detecta kit sem a quantidade no nome.

    O preço é de 2 a 4 unidades pela mediana das outras lojas (precisa de 3 ou mais).

    Args:
        offer: Oferta a avaliar.
        prices: Preço por unidade de cada oferta do produto.

    Returns:
        O número de unidades provável, ou None se não parece kit.
    """
    others = [p for offer_id, p in prices.items() if offer_id != offer.id]
    if offer.last_price is None or len(others) < 3 or pack_size(offer.title) != 1:
        return None  # pack_size ≠ 1: o nome já diz a quantidade
    ratio = offer.last_price / statistics.median(others)
    if not Decimal("1.5") <= ratio <= Decimal("4.2"):
        return None
    return min(4, max(2, round(ratio / Decimal("0.9"))))  # kit sai ~10% mais barato por unidade


def too_cheap(offer: Offer, prices: dict[int, Decimal]) -> Decimal | None:
    """Detecta preço por unidade abaixo da metade da mediana das outras lojas.

    Precisa de 2 lojas ou mais. Quase sempre é outro produto (versão menor, acessório,
    peça) com nome parecido.

    Args:
        offer: Oferta a avaliar.
        prices: Preço por unidade de cada oferta do produto.

    Returns:
        A mediana das outras lojas, se o preço é barato demais; senão, None.
    """
    others = [p for offer_id, p in prices.items() if offer_id != offer.id]
    price = unit_price(offer.title, offer.last_price)
    if price is None or len(others) < 2:
        return None
    median = statistics.median(others)
    return median if price < median / 2 else None


def remove_outliers(prices: list[Decimal]) -> list[Decimal]:
    """Tira anúncio que não é o produto (acessório, peça).

    Sai o preço com menos da metade ou mais do dobro da mediana, com 3 preços ou mais.
    Uma oferta boa de verdade (ex.: 15% abaixo) fica.

    Args:
        prices: Preços das lojas.

    Returns:
        Os preços sem os absurdos.
    """
    if len(prices) < 3:
        return prices
    median = statistics.median(prices)
    return [p for p in prices if median / 2 <= p <= median * 2]


@dataclass
class Day:
    """Um dia do histórico (datas em UTC).

    Attributes:
        day: Data.
        prices: Preço que valia em cada oferta no fim do dia (id → preço; só em estoque).
        stores_median: Mediana das lojas naquele dia.
        reference: Valor médio acumulado até ali.
    """

    day: date
    prices: dict[int, Decimal]  # offer_id → preço (só em estoque)
    stores_median: Decimal
    reference: Decimal


def google_seed(product: Product) -> Decimal | None:
    """Meio da faixa "O preço normalmente é de X–Y" do Google.

    É o primeiro dia do valor médio.

    Args:
        product: Produto.

    Returns:
        O meio da faixa, ou None se o Google não informou.
    """
    if product.typical_price_low is None or product.typical_price_high is None:
        return None
    return (product.typical_price_low + product.typical_price_high) / 2


def daily_history(session: Session, product_id: int, today: date | None = None) -> list[Day]:
    """Histórico dia a dia do produto, do primeiro preço até hoje.

    A última leitura do dia vale; o preço de cada loja continua valendo até a próxima
    leitura ou até ficar 21 dias sem atualização. Dias sem nenhuma loja ficam de fora.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
        today: Último dia do histórico; padrão: hoje (UTC).

    Returns:
        Os dias, com preços, mediana e valor médio acumulado.
    """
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
    """Calcula o valor médio atual do produto.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
        today: Dia de referência; padrão: hoje (UTC).

    Returns:
        O valor médio do último dia, só a faixa do Google se ainda não há preços, ou None.
    """
    history = daily_history(session, product_id, today)
    if history:
        return history[-1].reference
    product = session.get(Product, product_id)
    seed = google_seed(product) if product else None
    return seed.quantize(CENTS) if seed is not None else None


def update_reference(session: Session, product_id: int) -> Decimal | None:
    """Recalcula e grava o valor médio do produto.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.

    Returns:
        O valor médio novo, ou None se o produto não existe ou não tem preço.
    """
    product = session.get(Product, product_id)
    if product is None:
        return None
    product.reference_price = compute_reference(session, product_id)
    product.reference_updated_at = utcnow()
    session.add(product)
    session.commit()
    return product.reference_price


def set_store_enabled(session: Session, store: Store, enabled: bool) -> None:
    """Libera ou bloqueia a loja e recalcula o valor médio dos produtos que têm oferta nela.

    Loja bloqueada some de todos os produtos, não é consultada e sai do valor médio.

    Args:
        session: Sessão do banco.
        store: Loja.
        enabled: True libera; False bloqueia.
    """
    store.enabled = enabled
    session.add(store)
    session.commit()
    ids = session.exec(select(Offer.product_id).where(Offer.store_id == store.id).distinct())
    for product_id in ids.all():
        update_reference(session, product_id)
