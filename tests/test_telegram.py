"""Canais do Telegram: cadastro e mensagens que viram oferta dos produtos monitorados."""

from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.models import (
    Alert,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductStatus,
    Store,
    TelegramChannel,
)
from app.services import telegram
from app.sources import canonical_url
from app.sources import telegram as source
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from app.sources.telegram import ChannelError, ChannelPage
from helpers import html, make_offer, make_product

TV = 'Smart TV Samsung 50" Crystal UHD 4K U8000F'
FONE = "Fone de Ouvido JBL Tune 520BT Bluetooth Preto"
AMAZON_TV = "https://www.amazon.com.br/Smart-TV-Samsung/dp/B0TESTE123?tag=afiliado-20"
MAGALU_FONE = "https://www.magazineluiza.com.br/fone-jbl-tune-520bt/p/abc123/"
LINKS = {
    "https://amzn.to/tv50": AMAZON_TV,
    "https://divulgador.magalu.com/fone520": MAGALU_FONE,
    "https://amzn.to/airfryer": "https://www.amazon.com.br/dp/B0AIRFRYER",
}


def channel_page() -> ChannelPage:
    """A prévia do canal de teste (tests/fixtures/html/telegram/promocoes.html).

    Returns:
        O canal com as mensagens 100 a 104.
    """
    return source.parse(html("telegram/promocoes.html"), "promocoes_teste")


class Shop:
    """Substitui fetcher.resolve e load_product, registrando o que foi aberto."""

    def __init__(self, pages: dict[str, ProductData] | None = None) -> None:
        """Configura as páginas que existem.

        Args:
            pages: Página de cada link final; link sem página levanta BlockedError.
        """
        self.pages = pages or {}
        self.resolved: list[str] = []
        self.opened: list[str] = []

    def resolve(self, url: str) -> str:
        """Segue o link curto (substitui fetcher.resolve).

        Args:
            url: Link da mensagem.

        Returns:
            O link final da loja.
        """
        self.resolved.append(url)
        return LINKS.get(url, url)

    def load(self, url: str, adapter: str = "generic_jsonld") -> ProductData:
        """Lê a página (substitui load_product).

        Args:
            url: Link do produto.
            adapter: Leitor da loja (ignorado).

        Returns:
            Os dados configurados para o link.

        Raises:
            BlockedError: O link não tem página configurada.
        """
        self.opened.append(url)
        if url not in self.pages:
            raise BlockedError("bloqueado")
        return self.pages[url]


@pytest.fixture
def shop(monkeypatch: pytest.MonkeyPatch) -> Shop:
    """Lojas falsas: a página da TV na Amazon custa R$ 2.399 (R$ 2.599 em 10x).

    Args:
        monkeypatch: Fixture do pytest.

    Returns:
        O Shop, para conferir o que foi aberto.
    """
    tv_page = ProductData(
        title=TV,
        url="https://www.amazon.com.br/dp/B0TESTE123",
        store_domain="amazon.com.br",
        brand="Samsung",
        price_cash=Decimal("2399.00"),
        price_card=Decimal("2599.00"),
    )
    fake = Shop({"https://www.amazon.com.br/dp/B0TESTE123": tv_page})
    monkeypatch.setattr(telegram.fetcher, "resolve", fake.resolve)
    monkeypatch.setattr(telegram, "load_product", fake.load)
    monkeypatch.setattr(telegram.source, "read", lambda name: channel_page())
    return fake


@pytest.fixture
def notified() -> list:
    """Lista onde os alertas do PC são registrados.

    Returns:
        Lista vazia.
    """
    return []


def make_channel(session: Session, last_message_id: int = 100) -> TelegramChannel:
    """Cadastra o canal de teste, já lido até a mensagem dada.

    Args:
        session: Sessão do banco.
        last_message_id: Última mensagem já lida.

    Returns:
        O canal salvo.
    """
    channel = TelegramChannel(
        name="promocoes_teste", title="Promoções Teste", last_message_id=last_message_id
    )
    session.add(channel)
    session.commit()
    return channel


def check(session: Session, channel: TelegramChannel, notified: list) -> int:
    """Lê o canal registrando os alertas.

    Args:
        session: Sessão do banco.
        channel: Canal a ler.
        notified: Lista onde os alertas são registrados.

    Returns:
        Quantos alertas dispararam.
    """
    return telegram.check_channel(session, channel.id, notify=lambda *a: notified.append(a))


def offers_of(session: Session, product: Product) -> list[Offer]:
    """Ofertas do produto.

    Args:
        session: Sessão do banco.
        product: Produto.

    Returns:
        As ofertas, na ordem em que foram criadas.
    """
    return session.exec(select(Offer).where(Offer.product_id == product.id)).all()


def test_adding_a_channel_saves_its_name_and_skips_the_old_messages(
    session: Session, shop: Shop
) -> None:
    """O canal novo guarda o nome que mostra e só lê o que chegar depois do cadastro."""
    channel = telegram.add_channel(session, "https://t.me/s/Promocoes_Teste")
    assert (channel.name, channel.title) == ("promocoes_teste", "Promoções Teste")
    assert channel.last_message_id == 104
    assert channel.last_checked_at is not None
    assert shop.resolved == []  # as promoções antigas não são abertas


def test_adding_the_same_channel_twice_is_refused(session: Session, shop: Shop) -> None:
    """Canal já cadastrado não entra de novo, escrito de outro jeito ou não."""
    telegram.add_channel(session, "@promocoes_teste")
    with pytest.raises(ChannelError, match="já está cadastrado"):
        telegram.add_channel(session, "t.me/promocoes_teste")


def test_channel_without_public_preview_is_not_saved(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem prévia pública, o canal não é salvo e o motivo chega a quem cadastrou."""

    def private(name: str) -> ChannelPage:
        """Simula canal sem prévia.

        Args:
            name: Nome do canal.

        Raises:
            ChannelError: Sempre.
        """
        raise ChannelError("sem prévia pública")

    monkeypatch.setattr(telegram.source, "read", private)
    with pytest.raises(ChannelError, match="prévia pública"):
        telegram.add_channel(session, "@canal_privado")
    assert session.exec(select(TelegramChannel)).all() == []


def test_removing_a_channel_keeps_the_offers_it_brought(
    session: Session, shop: Shop, notified: list
) -> None:
    """Remover o canal para de ler as mensagens; as ofertas que ele trouxe ficam."""
    product = make_product(session, title=TV, brand="Samsung")
    channel = make_channel(session)
    check(session, channel, notified)
    telegram.remove_channel(session, channel.id)
    assert session.exec(select(TelegramChannel)).all() == []
    assert len(offers_of(session, product)) == 1
    telegram.remove_channel(session, 999)  # já removido: nada acontece


def test_promotion_of_a_monitored_product_becomes_an_offer_and_alerts(
    session: Session, shop: Shop, notified: list
) -> None:
    """A TV anunciada no canal entra como oferta, com o preço da página, e alerta."""
    product = make_product(session, title=TV, brand="Samsung", reference_price=Decimal("2800.00"))
    channel = make_channel(session)
    sent = check(session, channel, notified)

    [offer] = offers_of(session, product)
    assert offer.url == "https://www.amazon.com.br/dp/B0TESTE123"  # sem o rastreio do afiliado
    assert offer.match_status == MatchStatus.auto
    assert offer.price_source == "page"
    assert offer.last_price == Decimal("2599.00")  # o parcelado é o que conta
    assert sent == 1 and len(notified) == 1
    assert session.exec(select(Alert)).one().price == Decimal("2599.00")
    session.refresh(channel)
    assert channel.last_message_id == 104
    assert channel.offers_found == 1
    assert channel.last_error is None


def test_store_that_blocks_reading_uses_the_price_of_the_message(
    session: Session, shop: Shop, notified: list
) -> None:
    """Magalu não é aberta: vale o preço da mensagem, marcado como vindo do Telegram."""
    product = make_product(session, title=FONE, brand="JBL", reference_price=Decimal("300.00"))
    channel = make_channel(session)
    check(session, channel, notified)

    [offer] = offers_of(session, product)
    assert offer.url == canonical_url(MAGALU_FONE)
    assert offer.price_source == "telegram"
    assert offer.last_price == Decimal("199.90")
    assert MAGALU_FONE not in shop.opened
    assert len(notified) == 1


def test_promotion_of_another_product_does_not_open_the_link(
    session: Session, shop: Shop, notified: list
) -> None:
    """Mensagem que não é de nenhum produto monitorado nem segue o link."""
    make_product(session, title="Geladeira Brastemp Frost Free 375L Inox", brand="Brastemp")
    channel = make_channel(session)
    assert check(session, channel, notified) == 0
    assert shop.resolved == []
    assert session.exec(select(Offer)).all() == []
    session.refresh(channel)
    assert channel.last_message_id == 104  # lidas, mesmo sem nada para os produtos


def test_messages_already_read_are_not_read_again(
    session: Session, shop: Shop, notified: list
) -> None:
    """Só as mensagens depois da última lida contam."""
    make_product(session, title=TV, brand="Samsung")
    channel = make_channel(session, last_message_id=104)
    check(session, channel, notified)
    assert shop.resolved == []


def test_paused_product_is_not_searched_in_the_channels(
    session: Session, shop: Shop, notified: list
) -> None:
    """Só produto monitorado ganha oferta pelo Telegram."""
    product = make_product(session, title=TV, brand="Samsung", status=ProductStatus.paused)
    check(session, make_channel(session), notified)
    assert offers_of(session, product) == []


def test_offer_the_user_rejected_does_not_come_back_from_the_channel(
    session: Session, shop: Shop, notified: list
) -> None:
    """Oferta que a pessoa disse que não é o produto continua fora."""
    product = make_product(session, title=TV, brand="Samsung")
    rejected = make_offer(
        session,
        product,
        "amazon",
        "3000.00",
        status=MatchStatus.rejected,
        url="https://www.amazon.com.br/dp/B0TESTE123",
    )
    check(session, make_channel(session), notified)
    session.refresh(rejected)
    assert rejected.match_status == MatchStatus.rejected
    assert len(session.exec(select(PriceSnapshot)).all()) == 1  # nenhuma leitura nova


def test_link_of_a_blocked_store_is_ignored(session: Session, shop: Shop, notified: list) -> None:
    """Loja na lista negra não ganha oferta nem é aberta."""
    product = make_product(session, title=TV, brand="Samsung")
    amazon = session.exec(select(Store).where(Store.slug == "amazon")).one()
    amazon.enabled = False
    session.add(amazon)
    session.commit()
    check(session, make_channel(session), notified)
    assert offers_of(session, product) == []
    assert shop.opened == []


def test_existing_offer_gets_the_new_price_and_keeps_the_confirmation(
    session: Session, shop: Shop, notified: list
) -> None:
    """A oferta que já existia ganha a leitura nova e continua confirmada."""
    product = make_product(session, title=TV, brand="Samsung")
    offer = make_offer(
        session,
        product,
        "amazon",
        "3000.00",
        status=MatchStatus.confirmed,
        url="https://www.amazon.com.br/dp/B0TESTE123",
    )
    channel = make_channel(session)
    check(session, channel, notified)
    session.refresh(offer)
    assert offer.match_status == MatchStatus.confirmed
    assert offer.last_price == Decimal("2599.00")
    session.refresh(channel)
    assert channel.offers_found == 0  # não é oferta nova


def test_page_of_another_product_is_refused(session: Session, shop: Shop, notified: list) -> None:
    """O nome da mensagem bate, mas a página é de outro produto (GTIN diferente)."""
    product = make_product(session, title=TV, brand="Samsung", gtin="7890000000001")
    shop.pages["https://www.amazon.com.br/dp/B0TESTE123"].gtin = "7890000000002"
    check(session, make_channel(session), notified)
    assert offers_of(session, product) == []


def test_pack_from_the_channel_respects_the_pack_lock(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Produto que não aceita pack não ganha pack pelo Telegram."""
    product = make_product(session, title=FONE, brand="JBL", allow_packs=False)
    pack = channel_page()
    pack.messages[2].text = pack.messages[2].text.replace(FONE, f"Kit 2 {FONE}")
    monkeypatch.setattr(telegram.source, "read", lambda name: pack)
    check(session, make_channel(session), notified)
    assert offers_of(session, product) == []


def test_unknown_site_that_opens_becomes_a_store_read_directly(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loja nova cuja página abre com preço passa a ser lida a cada verificação."""
    product = make_product(session, title=FONE, brand="JBL")
    url = "https://www.lojanova.com.br/fone-jbl-tune-520bt"
    monkeypatch.setitem(LINKS, "https://divulgador.magalu.com/fone520", url)
    shop.pages[url] = ProductData(
        title=FONE, url=url, store_domain="lojanova.com.br", price_cash=Decimal("189.00")
    )
    check(session, make_channel(session), notified)
    [offer] = offers_of(session, product)
    assert session.get(Store, offer.store_id).adapter == "generic_jsonld"
    assert offer.price_source == "page"


def test_unknown_site_that_blocks_uses_the_message_price(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loja nova que bloqueia fica com o preço da mensagem, sem abrir de novo."""
    product = make_product(session, title=FONE, brand="JBL")
    url = "https://www.outraloja.com.br/fone-jbl-tune-520bt"
    monkeypatch.setitem(LINKS, "https://divulgador.magalu.com/fone520", url)
    check(session, make_channel(session), notified)
    [offer] = offers_of(session, product)
    assert session.get(Store, offer.store_id).adapter == "google_shopping"
    assert offer.price_source == "telegram"
    assert offer.last_price == Decimal("199.90")


def test_message_without_price_from_a_store_that_blocks_is_skipped(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem preço na página nem na mensagem, não há o que gravar."""
    product = make_product(session, title=FONE, brand="JBL")
    page = channel_page()
    page.messages[2].text = page.messages[2].text.replace("R$ 199,90 no Pix", "Corre!")
    monkeypatch.setattr(telegram.source, "read", lambda name: page)
    check(session, make_channel(session), notified)
    assert offers_of(session, product) == []


def test_link_that_cannot_be_followed_is_skipped(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Link para endereço interno (ou inválido) é pulado sem parar a leitura."""
    product = make_product(session, title=TV, brand="Samsung")

    def refuse(url: str) -> str:
        """Simula link recusado pela proteção de SSRF.

        Args:
            url: Link da mensagem.

        Raises:
            InvalidUrlError: Sempre.
        """
        raise telegram.fetcher.InvalidUrlError("endereço interno")

    monkeypatch.setattr(telegram.fetcher, "resolve", refuse)
    channel = make_channel(session)
    check(session, channel, notified)
    assert offers_of(session, product) == []
    session.refresh(channel)
    assert channel.last_message_id == 104


def test_channel_that_fails_keeps_the_error_and_the_others_go_on(
    session: Session, shop: Shop, notified: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Canal com problema guarda o erro; os outros continuam sendo lidos."""
    make_product(session, title=TV, brand="Samsung")
    broken = TelegramChannel(name="canal_quebrado", title="Quebrado")
    session.add(broken)
    working = make_channel(session)

    def read(name: str) -> ChannelPage:
        """Só o canal de teste responde.

        Args:
            name: Nome do canal.

        Returns:
            A prévia do canal de teste.

        Raises:
            ChannelError: Para o canal quebrado.
        """
        if name == "canal_quebrado":
            raise ChannelError("O Telegram respondeu HTTP 503.")
        return channel_page()

    monkeypatch.setattr(telegram.source, "read", read)
    telegram.check_all(notify=lambda *a: notified.append(a))
    session.expire_all()
    assert "503" in session.get(TelegramChannel, broken.id).last_error
    assert session.get(TelegramChannel, working.id).last_message_id == 104
    assert len(session.exec(select(Offer)).all()) == 1


def test_unexpected_failure_of_a_channel_is_logged_and_the_others_go_on(
    session: Session, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Erro inesperado num canal não derruba a leitura dos outros."""
    make_channel(session)
    calls = []

    def boom(session: Session, channel_id: int, notify: object = None) -> int:
        """Falha sempre.

        Args:
            session: Sessão do banco.
            channel_id: Id do canal.
            notify: Ignorado.

        Raises:
            RuntimeError: Sempre.
        """
        calls.append(channel_id)
        raise RuntimeError("bug")

    monkeypatch.setattr(telegram, "check_channel", boom)
    telegram.check_all()
    assert len(calls) == 1


def test_checking_a_removed_channel_does_nothing(
    session: Session, shop: Shop, notified: list
) -> None:
    """Canal apagado enquanto a leitura esperava a vez: nada a fazer."""
    assert telegram.check_channel(session, 999) == 0
