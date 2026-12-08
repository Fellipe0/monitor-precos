"""Verificação periódica dos preços e a regra do alerta."""

import logging
from datetime import timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app import db
from app.mobile import alerts
from app.models import (
    VALID_MATCH,
    Alert,
    Offer,
    PriceSnapshot,
    Product,
    ProductStatus,
    Store,
    utcnow,
)
from app.money import brl
from app.services import discovery, notifier, pricing
from app.sources import load_product, page_readable
from app.sources.base import ParseError

log = logging.getLogger(__name__)

MAX_FAILURES = 5
REPEAT_AFTER = timedelta(hours=24)


def _check_offer(session: Session, offer: Offer, store: Store) -> PriceSnapshot | None:
    """Lê o preço atual da oferta na página da loja.

    Qualquer falha fica na oferta, sem parar as outras; depois de 5 falhas seguidas, a
    oferta é desativada.

    Args:
        session: Sessão do banco.
        offer: Oferta a ler.
        store: Loja da oferta.

    Returns:
        A leitura nova (ainda não gravada), ou None se falhou.
    """
    try:
        data = load_product(offer.url, store.adapter)
        if data.price_cash is None:
            raise ParseError("a página não mostra o preço")
    except Exception as exc:  # qualquer falha de uma oferta fica nela, sem parar as outras
        offer.consecutive_failures += 1
        offer.last_error = str(exc)[:500] or exc.__class__.__name__
        if offer.consecutive_failures >= MAX_FAILURES:
            offer.is_active = False
            log.warning("Oferta %s desativada após %d falhas: %s", offer.url, MAX_FAILURES, exc)
        session.add(offer)
        return None
    snapshot = PriceSnapshot(
        offer_id=offer.id,
        price_cash=data.price_cash,
        price_card=data.price_card,
        in_stock=data.in_stock,
    )
    offer.last_price = snapshot.price
    offer.last_checked_at = snapshot.captured_at
    offer.last_error = None
    offer.consecutive_failures = 0
    offer.price_source = "page"
    session.add_all([offer, snapshot])
    return snapshot


def should_alert(
    product: Product, offer: Offer, snapshot: PriceSnapshot, last_alert: Alert | None
) -> bool:
    """Diz se a leitura merece alerta de preço baixo.

    Alerta quando o produto está sendo monitorado, a oferta é válida e tem estoque e o
    preço (por unidade, em pack) está pelo menos o gatilho abaixo do valor médio. A mesma
    oferta só alerta de novo em 24 h se o preço cair mais.

    Args:
        product: Produto.
        offer: Oferta lida.
        snapshot: Leitura nova.
        last_alert: Último alerta da oferta, se houver.

    Returns:
        True se deve alertar.
    """
    if product.status != ProductStatus.monitoring or product.reference_price is None:
        return False
    if offer.match_status not in VALID_MATCH or not snapshot.in_stock:
        return False
    price = pricing.unit_price(offer.title, snapshot.price)  # pack: por unidade
    limit = product.reference_price * (1 - product.alert_threshold_pct / Decimal(100))
    if price > limit:
        return False
    if last_alert is not None and last_alert.sent_at > snapshot.captured_at - REPEAT_AFTER:
        return price < last_alert.price  # só repete em 24h se caiu mais
    return True


def _last_alert(session: Session, offer_id: int) -> Alert | None:
    """Último alerta enviado para a oferta.

    Args:
        session: Sessão do banco.
        offer_id: Id da oferta.

    Returns:
        O alerta mais recente, ou None.
    """
    return session.exec(
        select(Alert).where(Alert.offer_id == offer_id).order_by(col(Alert.sent_at).desc())
    ).first()


def check_product(session: Session, product_id: int, notify=None) -> int:
    """Verifica as ofertas válidas do produto e alerta sobre preços baixos.

    Antes, compara de novo as ofertas com as regras de hoje; lojas bloqueadas ou que
    bloqueiam leitura ficam de fora. Depois, atualiza o valor médio.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
        notify: Função que mostra a notificação; padrão: notifier.notify.

    Returns:
        Quantos alertas disparou.
    """
    notify = notify or notifier.notify
    product = session.get(Product, product_id)
    if product is None or product.status != ProductStatus.monitoring:
        return 0
    discovery.recheck(session, product)  # oferta que não bate mais sai antes de alertar
    offers = session.exec(
        select(Offer).where(
            Offer.product_id == product_id,
            Offer.is_active,
            col(Offer.match_status).in_(VALID_MATCH),
        )
    ).all()
    checked = []
    for offer in offers:
        store = session.get(Store, offer.store_id)
        if not store.enabled or not page_readable(store.adapter):
            continue  # lista negra; ou loja que bloqueia: o preço vem da redescoberta semanal
        snapshot = _check_offer(session, offer, store)
        if snapshot is not None:
            checked.append((offer, store, snapshot))
    session.commit()
    sent = _send_alerts(session, product, checked, notify)
    pricing.update_reference(session, product_id)
    return sent


def _send_alerts(session: Session, product: Product, checked: list, notify) -> int:
    """Avalia o alerta para cada (oferta, loja, leitura) recém-lido.

    Compara com o valor médio de ANTES destas leituras (quem chama o atualiza depois):
    senão o próprio preço baixo puxaria a média para baixo e esconderia o alerta. O aviso
    vai para o PC e para os celulares; falhar ao avisar não impede o registro do alerta.

    Args:
        session: Sessão do banco.
        product: Produto.
        checked: Tuplas (oferta, loja, leitura).
        notify: Função que mostra a notificação no PC.

    Returns:
        Quantos alertas enviou.
    """
    sent = 0
    for offer, store, snapshot in checked:
        if not should_alert(product, offer, snapshot, _last_alert(session, offer.id)):
            continue
        reference = product.reference_price
        price = pricing.unit_price(offer.title, snapshot.price)
        alert = Alert(
            product_id=product.id,
            offer_id=offer.id,
            price=price,
            reference_price=reference,
        )
        session.add(alert)
        session.commit()
        pct_below = ((reference - price) / reference * 100).quantize(Decimal("0.1"))
        where = store.name
        if pack := pricing.pack_note(offer.title):  # o aviso diz o que tem de comprar
            where += f" (pack com {pack}: {brl(snapshot.price)} no total)"
        try:
            notify(product.title, where, price, reference, pct_below, offer.url)
        except Exception:
            log.exception("Falha ao avisar do alerta %s", alert.id)
        try:  # celulares: a notificação sai daqui do PC, direto para o celular
            title, body = notifier.format_message(product.title, where, price, reference, pct_below)
            alerts.notify_phones(session, title, body, product.id, offer.url)
        except Exception:
            log.exception("Falha ao avisar os celulares do alerta %s", alert.id)
        sent += 1
    return sent


def _each_monitoring(job) -> None:
    """Roda a tarefa para cada produto monitorado, cada um com sessão própria.

    Um produto com problema não para os outros.

    Args:
        job: Função (sessão, id do produto).
    """
    with db.new_session() as session:
        ids = session.exec(
            select(Product.id).where(Product.status == ProductStatus.monitoring)
        ).all()
    for product_id in ids:
        with db.new_session() as session:
            try:
                job(session, product_id)
            except Exception:  # um produto com problema não para os outros
                log.exception("Falha ao processar o produto %s", product_id)


def check_all() -> None:
    """Verifica os preços de todos os produtos monitorados."""
    _each_monitoring(check_product)


def rediscover(session: Session, product_id: int, notify=None) -> int:
    """Busca semanal de um produto, com alerta sobre os preços vindos da busca.

    Acha ofertas novas, atualiza os preços das lojas que bloqueiam leitura e o valor
    médio. Os preços lidos da página já passam pela verificação de 6 em 6 horas.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
        notify: Função que mostra a notificação; padrão: notifier.notify.

    Returns:
        Quantos alertas disparou.
    """
    started = utcnow()
    discovery.discover(session, product_id)
    product = session.get(Product, product_id)
    if product is None or product.status != ProductStatus.monitoring:
        return 0
    checked = []
    for offer in session.exec(
        select(Offer).where(
            Offer.product_id == product_id,
            Offer.is_active,
            Offer.price_source != "page",
            col(Offer.match_status).in_(VALID_MATCH),
        )
    ):
        snapshot = pricing.latest_snapshot(session, offer.id)
        store = session.get(Store, offer.store_id)
        if store.enabled and snapshot is not None and snapshot.captured_at >= started:
            checked.append((offer, store, snapshot))
    sent = _send_alerts(session, product, checked, notify or notifier.notify)
    pricing.update_reference(session, product_id)
    return sent


def weekly_rediscovery() -> None:
    """Refaz a busca em outras lojas de todos os produtos monitorados."""
    _each_monitoring(rediscover)
