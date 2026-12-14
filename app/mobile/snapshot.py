"""A lista que vai para o celular: produtos, voos, lojas e lixeira, com os gráficos (até 1 ano).

Só o que a tela do celular mostra. Nada de chaves de API, termos de busca ou dados da máquina.
Valores em texto ("190.00"), como no banco, para não perder centavos no caminho.
"""

import hashlib
import json
import time
from datetime import timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app import __version__, scheduler
from app.models import (
    VALID_MATCH,
    Flight,
    FlightStatus,
    Offer,
    Product,
    ProductStatus,
    Store,
    utcnow,
)
from app.services import flights, history, listing, pricing, products
from app.sources import serpapi_flights

HISTORY_DAYS = 365  # o "Tudo" do gráfico do PC, até um ano
# Ordem da aba Voos do PC: monitorados, sem monitorar (pausados e comprados) e encerrados.
FLIGHT_ORDER = {
    FlightStatus.monitoring: 0,
    FlightStatus.paused: 1,
    FlightStatus.purchased: 1,
    FlightStatus.ended: 2,
}


def _money(value: Decimal | None) -> str | None:
    """Valor em texto, como no banco, para não perder centavos no caminho.

    Args:
        value: Valor em reais.

    Returns:
        O valor em texto ("190.00"), ou None.
    """
    return None if value is None else str(value)


def _epoch(moment) -> float | None:
    """Converte um momento em segundos desde 1970 (UTC).

    Args:
        moment: Momento; sem fuso, é tratado como UTC (o SQLite devolve sem fuso).

    Returns:
        Os segundos desde 1970, ou None.
    """
    if moment is None:
        return None
    if moment.tzinfo is None:  # SQLite devolve sem fuso; gravamos sempre em UTC
        moment = moment.replace(tzinfo=utcnow().tzinfo)
    return moment.timestamp()


def _offers(session: Session, product: Product, stores: dict[int, Store]) -> list[dict]:
    """Ofertas válidas e com preço do produto, da mais barata para a mais cara.

    Lojas bloqueadas ficam de fora; pack conta pelo preço por unidade.

    Args:
        session: Sessão do banco.
        product: Produto.
        stores: Lojas por id.

    Returns:
        Uma linha por oferta: loja, preço, link, desvio do valor médio e última leitura.
    """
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


def _history(
    session: Session, product: Product, stores: dict[int, Store]
) -> tuple[list[dict], list[str]]:
    """As linhas do gráfico do PC (app/services/history.py), até 1 ano.

    Args:
        session: Sessão do banco.
        product: Produto.
        stores: Lojas por id.

    Returns:
        Um ponto por dia (data, valor médio, menor preço do dia e, em "s", o preço de cada
        loja do "Por loja") e os nomes dessas lojas, na ordem das linhas do PC.
    """
    since = utcnow().date() - timedelta(days=HISTORY_DAYS)
    days = [d for d in pricing.daily_history(session, product.id) if d.day >= since]
    offers = pricing.valid_offers(session, product.id)
    lines = history.store_lines(days, offers, {o.id: stores[o.store_id].name for o in offers})
    rows = [
        {
            "d": day.day.isoformat(),
            "avg": _money(day.reference),
            "best": _money(min(day.prices.values(), default=None)),
            "s": [_money(line["values"][i]) for line in lines],
        }
        for i, day in enumerate(days)
    ]
    return rows, [line["name"] for line in lines]


def _product(session: Session, card: dict, stores: dict[int, Store]) -> dict:
    """Monta um produto da lista do celular a partir do card da tela.

    Args:
        session: Sessão do banco.
        card: Card do produto (listing.card).
        stores: Lojas por id.

    Returns:
        Dados do produto, melhor oferta, valor médio, faixa do Google, gatilho do alerta,
        ofertas e histórico do gráfico.
    """
    product: Product = card["product"]
    rows, chart_stores = _history(session, product, stores)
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
        "chart_store": history.LOWEST,
        "chart_stores": chart_stores,
        "history": rows,
    }


def _flight(session: Session, flight: Flight) -> dict:
    """Monta um voo da aba Voos do celular, com o que a página do voo do PC mostra.

    Args:
        session: Sessão do banco.
        flight: Voo.

    Returns:
        Dados do voo, menor preço, valor médio, faixa do Google, alerta, opções de hoje e
        histórico do gráfico (até 1 ano).
    """
    quote = flights.latest_quote(session, flight.id)
    reference = flight.reference_price
    since = utcnow().date() - timedelta(days=HISTORY_DAYS)
    typical = (
        [_money(flight.typical_price_low), _money(flight.typical_price_high)]
        if flight.typical_price_low is not None and flight.typical_price_high is not None
        else None
    )
    options = [
        serpapi_flights.public(o)
        | {"deviation": _money(listing.deviation(Decimal(o["price"]), reference))}
        for o in flights.options(quote)
    ]
    for option in options[:1]:  # as lojas de hoje, com a diferença como na tela do PC
        option["sellers"] = [
            seller | {"deviation": _money(listing.deviation(Decimal(seller["price"]), reference))}
            for seller in option.get("sellers") or []
        ]
    store_lines = flights.store_history(session, flight).items()
    by_store = dict(list(store_lines)[: history.STORE_LINES])
    return {
        "id": flight.id,
        "title": flights.title(flight),
        "status": flight.status.value,
        "outbound": flight.outbound_date.isoformat(),
        "return_date": flight.return_date.isoformat() if flight.return_date else None,
        "people": flights.people(flight),
        "nonstop": flight.nonstop,
        "route": f"{flight.origin.replace(',', ', ')} → {flight.destination.replace(',', ', ')}",
        "price": _money(flight.last_price),
        "summary": quote.summary if quote else None,
        "deviation": _money(listing.deviation(flight.last_price, reference)),
        "reference": _money(reference),
        "typical": typical,
        "threshold": _money(flight.alert_threshold_pct),
        "alert_price": _money(flights.alert_price(flight)),
        "level": flight.price_level,
        "checked_at": _epoch(flight.last_checked_at),
        "error": flight.last_error,
        "url": flight.google_flights_url,
        "options": options,
        "chart_stores": list(by_store),
        "history": [
            {
                "d": d.day.isoformat(),
                "avg": _money(d.reference),
                "best": _money(d.price),
                "s": [_money(prices.get(d.day)) for prices in by_store.values()],
            }
            for d in flights.daily_history(session, flight)
            if d.day >= since
        ],
    }


def _flights(session: Session) -> list[dict]:
    """Os voos da aba Voos, na ordem do PC, sem os da lixeira.

    Args:
        session: Sessão do banco.

    Returns:
        Um item por voo: monitorados, sem monitorar e encerrados, cada grupo pela data da ida.
    """
    rows = session.exec(
        select(Flight)
        .where(Flight.status != FlightStatus.trashed)
        .order_by(col(Flight.outbound_date), col(Flight.id))
    ).all()
    rows = sorted(rows, key=lambda f: FLIGHT_ORDER[f.status])
    return [_flight(session, f) for f in rows]


def _trash(session: Session) -> dict:
    """A lixeira do PC: produtos e voos, do mais recente para o mais antigo.

    Args:
        session: Sessão do banco.

    Returns:
        Produtos, voos e em quantos dias a lixeira apaga de vez.
    """
    trashed_products = session.exec(
        select(Product)
        .where(Product.status == ProductStatus.trashed)
        .order_by(col(Product.trashed_at).desc())
    ).all()
    trashed_flights = session.exec(
        select(Flight)
        .where(Flight.status == FlightStatus.trashed)
        .order_by(col(Flight.trashed_at).desc())
    ).all()
    return {
        "days": products.TRASH_DAYS,
        "products": [
            {"id": p.id, "title": p.title, "image": p.image_url, "trashed_at": _epoch(p.trashed_at)}
            for p in trashed_products
        ],
        "flights": [
            {"id": f.id, "title": flights.title(f), "trashed_at": _epoch(f.trashed_at)}
            for f in trashed_flights
        ],
    }


def build(session: Session) -> dict:
    """Monta a lista que vai para o celular: produtos, voos, lojas e lixeira.

    Args:
        session: Sessão do banco.

    Returns:
        Versão do formato, hora da montagem, última verificação, os produtos fora da lixeira,
        os voos, as lojas e a lixeira.
    """
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    context = listing.list_context(session)
    cards = context["active"] + context["inactive"]
    return {
        "v": 1,
        "pc_version": __version__,
        "generated_at": time.time(),
        "last_check_at": _epoch(scheduler.last_check()),
        "products": [
            _product(session, c, stores)
            for c in cards
            if c["product"].status != ProductStatus.trashed
        ],
        "flights": _flights(session),
        "stores": [
            {"id": s.id, "name": s.name, "domain": s.domain, "enabled": s.enabled}
            for s in sorted(stores.values(), key=lambda s: s.name.lower())
        ],
        "trash": _trash(session),
    }


def digest(data: dict) -> str:
    """Resumo da lista que muda só quando o conteúdo muda.

    A hora em que a lista foi montada não conta.

    Args:
        data: Lista montada por build().

    Returns:
        O SHA-256 do conteúdo, em hex.
    """
    content = {k: v for k, v in data.items() if k != "generated_at"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
