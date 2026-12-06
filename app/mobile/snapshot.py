"""A lista que vai para o celular: produtos, ofertas e histórico de 30 dias.

Só o que a tela do celular mostra. Nada de chaves de API, termos de busca ou dados da máquina.
Valores em texto ("190.00"), como no banco, para não perder centavos no caminho.
"""

import hashlib
import json
import time
from datetime import timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app import scheduler
from app.models import VALID_MATCH, Offer, Product, ProductStatus, Store, utcnow
from app.services import listing, pricing

HISTORY_DAYS = 30


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _epoch(moment) -> float | None:
    if moment is None:
        return None
    if moment.tzinfo is None:  # SQLite devolve sem fuso; gravamos sempre em UTC
        moment = moment.replace(tzinfo=utcnow().tzinfo)
    return moment.timestamp()


def _offers(session: Session, product: Product, stores: dict[int, Store]) -> list[dict]:
    offers = session.exec(
        select(Offer).where(
            Offer.product_id == product.id,
            Offer.is_active,
            col(Offer.match_status).in_(VALID_MATCH),
            col(Offer.last_price).is_not(None),
        )
    ).all()
    rows = []
    for offer in offers:
        if not stores[offer.store_id].enabled:
            continue
        price = pricing.unit_price(offer.title, offer.last_price)
        rows.append(
            {
                "store": stores[offer.store_id].name,
                "price": _money(price),
                "url": offer.url,
                "deviation": _money(listing.deviation(price, product.reference_price)),
                "checked_at": _epoch(offer.last_checked_at),
            }
        )
    rows.sort(key=lambda r: Decimal(r["price"]))
    return rows


def _history(session: Session, product: Product) -> list[dict]:
    since = utcnow().date() - timedelta(days=HISTORY_DAYS)
    return [
        {
            "d": day.day.isoformat(),
            "avg": _money(day.reference),
            "low": _money(min(day.prices.values())),
        }
        for day in pricing.daily_history(session, product.id)
        if day.day >= since
    ]


def _product(session: Session, card: dict, stores: dict[int, Store]) -> dict:
    product: Product = card["product"]
    typical = (
        [_money(product.typical_price_low), _money(product.typical_price_high)]
        if product.typical_price_low is not None and product.typical_price_high is not None
        else None
    )
    best = (
        {"price": _money(card["best_price"]), "store": card["best_store"], "url": card["best"].url}
        if card["best"]
        else None
    )
    return {
        "id": product.id,
        "title": product.title,
        "image": product.image_url,
        "status": product.status.value,
        "best": best,
        "reference": _money(product.reference_price),
        "deviation": _money(card["deviation"]),
        "typical": typical,
        "threshold": _money(product.alert_threshold_pct),
        "offers": _offers(session, product, stores),
        "history": _history(session, product),
    }


def build(session: Session) -> dict:
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    context = listing.list_context(session)
    cards = context["active"] + context["inactive"]
    return {
        "v": 1,
        "generated_at": time.time(),
        "last_check_at": _epoch(scheduler.last_check()),
        "products": [
            _product(session, c, stores)
            for c in cards
            if c["product"].status != ProductStatus.trashed
        ],
    }


def digest(data: dict) -> str:
    """Muda só quando o conteúdo muda (não a hora em que a lista foi montada)."""
    content = {k: v for k, v in data.items() if k != "generated_at"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
