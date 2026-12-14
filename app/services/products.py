"""Ciclo de vida do produto: monitorar, pausar, comprado e lixeira.

O que fica 30 dias na lixeira é apagado de vez.
"""

import logging
from datetime import datetime, timedelta

from sqlmodel import Session, col, delete, func, select

from app.models import (
    Alert,
    Flight,
    FlightStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductLink,
    ProductStatus,
    utcnow,
)
from app.sources import serpapi

log = logging.getLogger(__name__)

# Plano grátis da SerpApi: cada chave dá 250 buscas por mês e cada produto monitorado gasta
# 2 por semana (a lista e 1 produto do Google aberto): ~8,7 no mês, 10 no mês de 5 semanas,
# mais até 6 por cadastro ou botão. Cada chave cadastrada abre mais 23 vagas (23 × 8,7 = ~200
# das 240 do app; no mês de 5 semanas, 230); sem chave, vale o de uma.
MONITORING_PER_KEY = 23
# Voo checado todo dia gasta até 3 buscas por checagem (a lista, a volta mais barata e as lojas
# que vendem o voo): ~93 no mês, as vagas de 11 produtos (11 × 8,7 = ~96).
SLOTS_PER_FLIGHT = 11
TRASH_DAYS = 30


FULL = (
    "Você já monitora o máximo de produtos. Pause um para abrir vaga ou adicione outra "
    "chave da SerpApi."
)


class LimitReachedError(Exception):
    """Já está no máximo de produtos monitorados."""


def max_monitoring(session: Session) -> int:
    """Máximo de produtos monitorados ao mesmo tempo.

    Args:
        session: Sessão do banco.

    Returns:
        23 vagas por chave da SerpApi cadastrada (sem chave, as de uma).
    """
    return MONITORING_PER_KEY * max(1, len(serpapi.keys(session)))


def monitoring_count(session: Session) -> int:
    """Quantos produtos estão sendo monitorados.

    Args:
        session: Sessão do banco.

    Returns:
        O número de produtos com status "monitoring".
    """
    return session.exec(
        select(func.count()).select_from(Product).where(Product.status == ProductStatus.monitoring)
    ).one()


def used_slots(session: Session) -> int:
    """Vagas ocupadas: cada produto monitorado ocupa 1 e cada voo monitorado, 4.

    Args:
        session: Sessão do banco.

    Returns:
        As vagas ocupadas.
    """
    flights = session.exec(
        select(func.count()).select_from(Flight).where(Flight.status == FlightStatus.monitoring)
    ).one()
    return monitoring_count(session) + SLOTS_PER_FLIGHT * flights


def has_room(session: Session, needed: int = 1) -> bool:
    """Diz se cabem mais `needed` vagas.

    Args:
        session: Sessão do banco.
        needed: Vagas pedidas (1 para produto, 4 para voo).

    Returns:
        True se cabem.
    """
    return used_slots(session) + needed <= max_monitoring(session)


def set_status(session: Session, product: Product, status: ProductStatus) -> None:
    """Monitora, pausa ou marca como comprado (também tira da lixeira).

    Args:
        session: Sessão do banco.
        product: Produto a alterar.
        status: Status novo.

    Raises:
        ValueError: Pediu "trashed"; para a lixeira use trash().
        LimitReachedError: Voltar a monitorar passaria do máximo de vagas.
    """
    if status == ProductStatus.trashed:
        raise ValueError("use trash()")
    starting = status == ProductStatus.monitoring and product.status != ProductStatus.monitoring
    if starting and not has_room(session):
        raise LimitReachedError
    product.status = status
    product.purchased_at = utcnow() if status == ProductStatus.purchased else None
    product.trashed_at = None
    session.add(product)
    session.commit()


def trash(session: Session, product: Product) -> None:
    """Manda o produto para a lixeira.

    Args:
        session: Sessão do banco.
        product: Produto a mandar para a lixeira.
    """
    product.status = ProductStatus.trashed
    product.trashed_at = utcnow()
    session.add(product)
    session.commit()


def days_left(product: Product, now: datetime | None = None) -> int:
    """Dias até a lixeira apagar o produto de vez.

    Args:
        product: Produto.
        now: Momento de referência; padrão: agora.

    Returns:
        Os dias que faltam (30 se o produto não está na lixeira, nunca negativo).
    """
    if product.trashed_at is None:
        return TRASH_DAYS
    return max(0, TRASH_DAYS - ((now or utcnow()) - product.trashed_at).days)


def purge(session: Session, product_id: int) -> None:
    """Apaga o produto com ofertas, links, histórico de preços e alertas. Não tem volta.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
    """
    offer_ids = select(Offer.id).where(Offer.product_id == product_id)
    session.exec(delete(Alert).where(col(Alert.product_id) == product_id))
    session.exec(delete(PriceSnapshot).where(col(PriceSnapshot.offer_id).in_(offer_ids)))
    session.exec(delete(Offer).where(col(Offer.product_id) == product_id))
    session.exec(delete(ProductLink).where(col(ProductLink.product_id) == product_id))
    session.exec(delete(Product).where(col(Product.id) == product_id))
    session.commit()


def purge_expired(session: Session, now: datetime | None = None) -> int:
    """Apaga de vez o que está na lixeira há 30 dias ou mais.

    Args:
        session: Sessão do banco.
        now: Momento de referência; padrão: agora.

    Returns:
        Quantos produtos foram apagados.
    """
    limit = (now or utcnow()) - timedelta(days=TRASH_DAYS)
    ids = session.exec(
        select(Product.id).where(
            Product.status == ProductStatus.trashed, col(Product.trashed_at) <= limit
        )
    ).all()
    for product_id in ids:
        purge(session, product_id)
    if ids:
        log.info("Lixeira: %d produto(s) apagado(s) de vez", len(ids))
    return len(ids)
