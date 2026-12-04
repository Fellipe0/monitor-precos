"""Ciclo de vida do produto: monitorar, pausar, comprado e lixeira (apagado de vez em 30 dias)."""

import logging
from datetime import datetime, timedelta

from sqlmodel import Session, col, delete, func, select

from app.models import Alert, Offer, PriceSnapshot, Product, ProductLink, ProductStatus, utcnow
from app.sources import serpapi_shopping

log = logging.getLogger(__name__)

# Plano grátis da SerpApi: cada chave dá 250 buscas por mês e cada produto monitorado gasta
# 2 por semana (a lista e 1 produto do Google aberto): ~8,7 no mês, 10 no mês de 5 semanas,
# mais até 6 por cadastro ou botão. Cada chave cadastrada abre mais 23 vagas (23 × 8,7 = ~200
# das 240 do app; no mês de 5 semanas, 230); sem chave, vale o de uma.
MONITORING_PER_KEY = 23
TRASH_DAYS = 30


class LimitReachedError(Exception):
    """Já está no máximo de produtos monitorados."""


def max_monitoring(session: Session) -> int:
    return MONITORING_PER_KEY * max(1, len(serpapi_shopping.keys(session)))


def monitoring_count(session: Session) -> int:
    return session.exec(
        select(func.count()).select_from(Product).where(Product.status == ProductStatus.monitoring)
    ).one()


def set_status(session: Session, product: Product, status: ProductStatus) -> None:
    """Monitorar, pausar ou marcar como comprado (também tira da lixeira)."""
    if status == ProductStatus.trashed:
        raise ValueError("use trash()")
    starting = status == ProductStatus.monitoring and product.status != ProductStatus.monitoring
    if starting and monitoring_count(session) >= max_monitoring(session):
        raise LimitReachedError
    product.status = status
    product.purchased_at = utcnow() if status == ProductStatus.purchased else None
    product.trashed_at = None
    session.add(product)
    session.commit()


def trash(session: Session, product: Product) -> None:
    product.status = ProductStatus.trashed
    product.trashed_at = utcnow()
    session.add(product)
    session.commit()


def days_left(product: Product, now: datetime | None = None) -> int:
    """Dias até a lixeira apagar o produto de vez."""
    if product.trashed_at is None:
        return TRASH_DAYS
    return max(0, TRASH_DAYS - ((now or utcnow()) - product.trashed_at).days)


def purge(session: Session, product_id: int) -> None:
    """Apaga o produto com ofertas, histórico de preços e alertas. Não tem volta."""
    offer_ids = select(Offer.id).where(Offer.product_id == product_id)
    session.exec(delete(Alert).where(col(Alert.product_id) == product_id))
    session.exec(delete(PriceSnapshot).where(col(PriceSnapshot.offer_id).in_(offer_ids)))
    session.exec(delete(Offer).where(col(Offer.product_id) == product_id))
    session.exec(delete(ProductLink).where(col(ProductLink.product_id) == product_id))
    session.exec(delete(Product).where(col(Product.id) == product_id))
    session.commit()


def purge_expired(session: Session, now: datetime | None = None) -> int:
    """Apaga de vez o que está na lixeira há 30 dias ou mais. Devolve quantos apagou."""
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
