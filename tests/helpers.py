"""Atalhos para montar dados de teste."""

import itertools
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlmodel import Session, select

from app.models import Flight, MatchStatus, Offer, PriceSnapshot, Product, Store, utcnow

FIXTURES = Path(__file__).parent / "fixtures"
# o relógio do Windows anda de ~16 ms em ~16 ms: o horário sozinho repete entre duas ofertas
_serial = itertools.count(1)


def store(session: Session, slug: str) -> Store:
    """Loja aprovada pelo slug.

    Args:
        session: Sessão do banco.
        slug: Slug da loja ("kabum", "amazon"...).

    Returns:
        A loja.
    """
    return session.exec(select(Store).where(Store.slug == slug)).one()


def make_product(session: Session, **fields) -> Product:
    """Cria e salva um produto, com nome e link padrão.

    Args:
        session: Sessão do banco.
        **fields: Campos do produto que mudam o padrão.

    Returns:
        O produto salvo.
    """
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
    """Cria e salva uma oferta; com preço, já grava a leitura no histórico.

    Args:
        session: Sessão do banco.
        product: Produto da oferta.
        slug: Loja da oferta.
        price: Preço em texto; None cria a oferta sem preço.
        in_stock: Se está disponível.
        checked_at: Momento da leitura; padrão: agora.
        status: Resultado da comparação.
        url: Link; padrão: um link único na loja.
        **fields: Outros campos da oferta (title muda o nome).

    Returns:
        A oferta salva.
    """
    checked_at = checked_at or utcnow()
    unique = f"{slug}-{utcnow().timestamp()}-{next(_serial)}"
    offer = Offer(
        product_id=product.id,
        store_id=store(session, slug).id,
        url=url or f"https://www.{store(session, slug).domain}/item/{unique}",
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
    """Grava uma leitura de preço da oferta.

    Args:
        session: Sessão do banco.
        offer: Oferta lida.
        price: Preço à vista em texto.
        in_stock: Se estava disponível.
        at: Momento da leitura; padrão: agora.
        card: Preço parcelado em texto, se houver.

    Returns:
        A leitura salva.
    """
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
    """Página salva em tests/fixtures/html.

    Args:
        name: Caminho do arquivo dentro de tests/fixtures/html.

    Returns:
        O HTML da página.
    """
    return (FIXTURES / "html" / name).read_text(encoding="utf-8")


def make_flight(session: Session, **fields: object) -> Flight:
    """Cria e salva um voo monitorado: São Paulo ⇄ Lisboa, 2 adultos.

    Args:
        session: Sessão do banco.
        **fields: Campos do voo que mudam o padrão.

    Returns:
        O voo salvo.
    """
    base = {
        "origin": "GRU,CGH", "origin_name": "São Paulo", "destination": "LIS",
        "destination_name": "Lisboa", "outbound_date": date(2027, 3, 12),
        "return_date": date(2027, 3, 26), "adults": 2,
    }  # fmt: skip
    flight = Flight(**{**base, **fields})
    session.add(flight)
    session.commit()
    return flight
