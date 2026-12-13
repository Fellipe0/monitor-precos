"""Canais do Telegram: promoções dos produtos monitorados viram oferta e podem alertar.

A cada leitura, as mensagens novas de cada canal cadastrado são comparadas com os produtos
monitorados, pela mesma comparação das ofertas da busca. Só a mensagem que bate segue o link:
a página da loja é lida (com o preço que conta, o parcelado) e, se a loja bloqueia leitura,
vale o preço da própria mensagem. Daí a oferta entra (ou ganha o preço novo) e o alerta é
avaliado como numa verificação. Ler os canais não gasta buscas da SerpApi.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlmodel import Session, select

from app import db
from app.models import (
    Condition,
    MatchStatus,
    Offer,
    Product,
    ProductStatus,
    Store,
    TelegramChannel,
    utcnow,
)
from app.services import discovery, monitor, notifier, pricing
from app.services.matching import MatchResult
from app.sources import (
    canonical_url,
    ensure_store,
    fetcher,
    find_store,
    load_product,
    page_readable,
    unwrap_login_wall,
)
from app.sources import telegram as source
from app.sources.base import Candidate, ProductData
from app.sources.telegram import ChannelError, Message

log = logging.getLogger(__name__)

Notify = Callable[..., None]  # notifier.notify ou um substituto nos testes

MAX_LINKS = 3  # links seguidos por mensagem: mensagem com muitos é lista, não promoção


@dataclass
class _Target:
    """Produto monitorado que a mensagem citou.

    Attributes:
        product: O produto.
        variants: O produto e os links dele (nomes para comparar).
        title: Linha da mensagem que bateu com o produto.
    """

    product: Product
    variants: list
    title: str


def add_channel(session: Session, typed: str) -> TelegramChannel:
    """Cadastra um canal público, conferindo que ele tem prévia.

    As mensagens que já estão no canal ficam de fora: as promoções antigas quase sempre já
    acabaram. Só o que chegar depois do cadastro é lido.

    Args:
        session: Sessão do banco.
        typed: Nome, @nome ou link do canal.

    Returns:
        O canal salvo.

    Raises:
        ChannelError: Nome inválido, canal repetido ou sem prévia pública.
    """
    name = source.channel_name(typed)
    if session.exec(select(TelegramChannel).where(TelegramChannel.name == name)).first():
        raise ChannelError(f"O canal @{name} já está cadastrado.")
    page = source.read(name)
    channel = TelegramChannel(
        name=name,
        title=page.title[:200],
        last_message_id=max((m.id for m in page.messages), default=0),
        last_checked_at=utcnow(),
    )
    session.add(channel)
    session.commit()
    log.info("Canal do Telegram @%s cadastrado", name)
    return channel


def remove_channel(session: Session, channel_id: int) -> None:
    """Tira o canal da lista; as ofertas que ele trouxe continuam.

    Args:
        session: Sessão do banco.
        channel_id: Id do canal.
    """
    channel = session.get(TelegramChannel, channel_id)
    if channel is not None:
        session.delete(channel)
        session.commit()
        log.info("Canal do Telegram @%s removido", channel.name)


def _monitored(session: Session) -> list[tuple[Product, list]]:
    """Produtos monitorados com os nomes de cada um.

    Args:
        session: Sessão do banco.

    Returns:
        Pares (produto, nomes para comparar).
    """
    products = session.exec(select(Product).where(Product.status == ProductStatus.monitoring)).all()
    return [(p, discovery.names(session, p)) for p in products]


def _best_line(variants: list, lines: list[str]) -> tuple[str, MatchResult]:
    """A linha da mensagem que mais se parece com o produto.

    Args:
        variants: Nomes do produto.
        lines: Linhas candidatas da mensagem.

    Returns:
        A linha e o resultado da comparação.
    """
    results = [
        (line, discovery.best_match(variants, Candidate(line, None, "", ""))) for line in lines
    ]
    return max(results, key=lambda item: item[1].score)


def _targets(message: Message, monitored: list[tuple[Product, list]]) -> list[_Target]:
    """Produtos que a mensagem cita, sem abrir nada.

    Args:
        message: Mensagem do canal.
        monitored: Produtos monitorados e seus nomes.

    Returns:
        Os produtos com que algum nome da mensagem bate (auto ou pending).
    """
    lines = source.title_lines(message.text)
    if not lines or not message.links:
        return []
    targets = []
    for product, variants in monitored:
        line, result = _best_line(variants, lines)
        if result.status != "rejected":
            targets.append(_Target(product, variants, line))
    return targets


def _read_page(url: str, store: Store | None) -> ProductData | None:
    """Lê a página do link, se a loja deixa.

    Args:
        url: Link final do produto.
        store: Loja do link; None para site que o app ainda não conhece.

    Returns:
        Os dados da página, ou None se a loja bloqueia ou a página não abriu.
    """
    if store is not None and not page_readable(store.adapter):
        return None  # loja que bloqueia: o preço vem da mensagem
    try:
        return load_product(url, store.adapter if store else "generic_jsonld")
    except Exception as exc:  # página fora do ar ou fora do padrão: vale a mensagem
        log.info("Telegram: não deu para ler %s (%s)", url, exc)
        return None


def _save(
    session: Session,
    target: _Target,
    url: str,
    store: Store | None,
    page: ProductData | None,
    message: Message,
    notify: Notify,
) -> tuple[bool, int]:
    """Grava a promoção como oferta do produto e avalia o alerta.

    Args:
        session: Sessão do banco.
        target: Produto citado.
        url: Link final do produto (canônico).
        store: Loja do link, se já existe.
        page: Dados da página, se ela abriu.
        message: Mensagem do canal.
        notify: Função que mostra a notificação no PC.

    Returns:
        (se a oferta é nova, quantos alertas disparou).
    """
    product = target.product
    offer = session.exec(
        select(Offer).where(Offer.product_id == product.id, Offer.url == url)
    ).first()
    if offer is not None and offer.match_status == MatchStatus.rejected:
        return False, 0  # a pessoa disse que não é o mesmo produto
    title = page.title if page else target.title
    if offer is None and not pricing.allowed(product, title):
        log.info("Telegram: fora pela trava de pack: %r", title)
        return False, 0
    decided = offer is not None and offer.match_status == MatchStatus.confirmed
    result = None
    if not decided:
        result = discovery.best_match(target.variants, page or Candidate(title, None, "", ""))
        if result.status == "rejected":
            log.info("Telegram: recusado %r: %s", title, ", ".join(result.reasons))
            return False, 0
    if page is not None and page.price_cash is not None:
        cash, card, in_stock, origin = page.price_cash, page.price_card, page.in_stock, "page"
    else:
        cash, card = source.message_prices(message.text)
        in_stock, origin = True, "telegram"
    if cash is None:
        return False, 0  # nem a página nem a mensagem dizem o preço
    if store is None:  # site novo: lido direto se a página abriu, senão só pelo preço de fora
        adapter = "generic_jsonld" if origin == "page" else "google_shopping"
        store = ensure_store(session, url, page.seller_name if page else None, adapter)
    new = offer is None
    if new:
        offer = Offer(product_id=product.id, store_id=store.id, url=url, title="")
    if not decided:
        offer.title = title[:500]
        offer.seller_name = page.seller_name if page else None
        condition = page.condition if page else "new"
        offer.condition = Condition(condition) if condition in set(Condition) else Condition.new
        offer.match_status = MatchStatus(result.status)
        offer.match_score = result.score
    offer.last_error = None
    snapshot = discovery.save_price(session, offer, cash, card, in_stock, origin)
    session.commit()
    log.info(
        "Telegram: %s em %s por %s (%s)", product.title, store.name, snapshot.price, message.url
    )
    sent = monitor.send_alerts(session, product, [(offer, store, snapshot)], notify)
    pricing.update_reference(session, product.id)
    return new, sent


def _process(
    session: Session, message: Message, monitored: list[tuple[Product, list]], notify: Notify
) -> tuple[int, int]:
    """Transforma uma mensagem em ofertas dos produtos que ela cita.

    Args:
        session: Sessão do banco.
        message: Mensagem do canal.
        monitored: Produtos monitorados e seus nomes.
        notify: Função que mostra a notificação no PC.

    Returns:
        (ofertas novas, alertas disparados).
    """
    targets = _targets(message, monitored)
    if not targets:
        return 0, 0
    added = sent = 0
    for link in message.links[:MAX_LINKS]:
        try:
            url = canonical_url(unwrap_login_wall(fetcher.resolve(link)))
        except fetcher.FetchError as exc:
            log.info("Telegram: link %s pulado (%s)", link, exc)
            continue
        store = find_store(session, url)
        if store is not None and not store.enabled:
            continue  # loja na lista negra
        page = _read_page(url, store)
        for target in targets:
            new, alerts = _save(session, target, url, store, page, message, notify)
            added += new
            sent += alerts
            store = store or find_store(session, url)  # o primeiro produto pode ter criado
    return added, sent


def check_channel(session: Session, channel_id: int, notify: Notify | None = None) -> int:
    """Lê as mensagens novas do canal e grava as promoções dos produtos monitorados.

    Args:
        session: Sessão do banco.
        channel_id: Id do canal.
        notify: Função que mostra a notificação no PC; padrão: notifier.notify.

    Returns:
        Quantos alertas disparou.

    Raises:
        ChannelError: O canal não pôde ser lido (o erro fica guardado nele).
    """
    channel = session.get(TelegramChannel, channel_id)
    if channel is None:
        return 0
    notify = notify or notifier.notify
    try:
        page = source.read(channel.name)
    except ChannelError as exc:
        channel.last_error = str(exc)[:500]
        channel.last_checked_at = utcnow()
        session.add(channel)
        session.commit()
        raise
    fresh = [m for m in page.messages if m.id > channel.last_message_id]
    monitored = _monitored(session) if fresh else []
    added = sent = 0
    for message in fresh:
        new, alerts = _process(session, message, monitored, notify)
        added += new
        sent += alerts
    channel.title = page.title[:200]
    channel.last_message_id = max([channel.last_message_id, *(m.id for m in fresh)])
    channel.last_checked_at = utcnow()
    channel.last_error = None
    channel.offers_found += added
    session.add(channel)
    session.commit()
    if fresh:
        log.info(
            "Telegram @%s: %d mensagens novas, %d ofertas novas", channel.name, len(fresh), added
        )
    return sent


def check_all(notify: Notify | None = None) -> None:
    """Lê todos os canais cadastrados, cada um com sessão própria.

    Um canal com problema não para os outros.

    Args:
        notify: Função que mostra a notificação no PC; padrão: notifier.notify.
    """
    with db.new_session() as session:
        ids = session.exec(select(TelegramChannel.id)).all()
    for channel_id in ids:
        with db.new_session() as session:
            try:
                check_channel(session, channel_id, notify)
            except ChannelError as exc:
                log.warning("Telegram: canal %s não lido: %s", channel_id, exc)
            except Exception:  # um canal com problema não para os outros
                log.exception("Falha ao ler o canal do Telegram %s", channel_id)
