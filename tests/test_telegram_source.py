"""Leitura da prévia pública de canais do Telegram (t.me/s/<canal>)."""

import socket
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.sources import telegram
from app.sources.telegram import ChannelError
from helpers import html


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """DNS falso que resolve todo host para um IP público, sem espera entre leituras.

    Args:
        monkeypatch: Fixture do pytest.
    """

    def getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list:
        """Resolve qualquer host para um IP público fixo.

        Args:
            host: Host (ignorado).
            port: Porta.
            *args: Ignorados.
            **kwargs: Ignorados.

        Returns:
            Um endereço IPv4 TCP.
        """
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("149.154.167.99", port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(settings, "request_min_delay_seconds", 0)
    monkeypatch.setattr(telegram.fetcher.random, "uniform", lambda a, b: 0)


@pytest.mark.parametrize(
    "typed",
    [
        "promocoes_teste",
        "@promocoes_teste",
        "Promocoes_Teste",
        "t.me/promocoes_teste",
        "https://t.me/promocoes_teste",
        "https://t.me/s/promocoes_teste",
        "https://t.me/promocoes_teste/101",
        "https://telegram.me/promocoes_teste",
        "  @promocoes_teste  ",
    ],
)
def test_channel_name_accepts_name_at_and_links(typed: str) -> None:
    """Nome, @nome e links do canal (com ou sem /s/ e número da mensagem) viram o nome."""
    assert telegram.channel_name(typed) == "promocoes_teste"


@pytest.mark.parametrize("typed", ["https://t.me/+convite123", "https://t.me/joinchat/AbCdEf"])
def test_invite_link_is_refused_as_private(typed: str) -> None:
    """Link de convite é de grupo ou canal privado: não tem prévia pública."""
    with pytest.raises(ChannelError, match="privado"):
        telegram.channel_name(typed)


@pytest.mark.parametrize("typed", ["", "abc", "1canal", "canal com espaço", "https://x.com/abc"])
def test_invalid_channel_name_is_refused(typed: str) -> None:
    """Nome curto, que começa com número, com espaço ou de outro site é recusado."""
    with pytest.raises(ChannelError):
        telegram.channel_name(typed)


def test_preview_page_lists_messages_with_text_links_and_date() -> None:
    """A prévia traz o nome do canal e cada mensagem com id, texto, links e data."""
    page = telegram.parse(html("telegram/promocoes.html"), "promocoes_teste")
    assert page.title == "Promoções Teste"
    assert [m.id for m in page.messages] == [100, 101, 102, 103, 104]
    tv = page.messages[1]
    assert tv.url == "https://t.me/promocoes_teste/101"
    assert tv.posted_at == datetime(2026, 12, 13, 12, 30, tzinfo=UTC)
    assert tv.text.splitlines()[0] == '🔥 Smart TV Samsung 50" Crystal UHD 4K U8000F'
    assert tv.links == ["https://amzn.to/tv50"]  # sem repetir a prévia e sem o t.me


def test_links_to_telegram_itself_are_left_out() -> None:
    """Convite e link de outro canal não são produto."""
    page = telegram.parse(html("telegram/promocoes.html"), "promocoes_teste")
    assert page.messages[4].links == []
    assert page.messages[3].text == ""  # só foto


def test_message_title_skips_emoji_price_link_and_coupon_lines() -> None:
    """O nome do produto é a primeira linha que não é preço, link ou cupom."""
    page = telegram.parse(html("telegram/promocoes.html"), "promocoes_teste")
    titles = [telegram.message_title(m.text) for m in page.messages]
    assert titles == [
        "Air Fryer Mondial 4L",
        'Smart TV Samsung 50" Crystal UHD 4K U8000F',
        "Fone de Ouvido JBL Tune 520BT Bluetooth Preto",
        None,  # só foto
        None,  # só o convite do grupo
    ]


def test_message_price_ignores_old_price_and_reads_installments() -> None:
    """'De R$ X por R$ Y' fica com Y; '10x de R$ Z' é o total parcelado."""
    text = "TV\nDe R$ 3.299 por R$ 2.399,00\nou 10x de R$ 259,90"
    assert telegram.message_prices(text) == (Decimal("2399.00"), Decimal("2599.00"))


def test_message_price_without_installments_has_no_card_price() -> None:
    """Sem parcelamento, só o preço à vista."""
    assert telegram.message_prices("Fone\nR$ 199,90 no Pix") == (Decimal("199.90"), None)


def test_message_price_with_installments_only_uses_the_total() -> None:
    """Só o parcelado: o total vale também como preço à vista."""
    assert telegram.message_prices("Fone\n12x R$ 25,00") == (Decimal("300.00"), Decimal("300.00"))


def test_message_without_price_has_none() -> None:
    """Mensagem sem R$ não tem preço."""
    assert telegram.message_prices("Fone JBL em promoção!") == (None, None)


def test_read_gets_the_public_preview(public_dns: None) -> None:
    """Lê t.me/s/<canal> e devolve as mensagens."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Responde a prévia do canal.

        Args:
            request: Pedido recebido.

        Returns:
            A página do canal.
        """
        seen.append(str(request.url))
        return httpx.Response(200, text=html("telegram/promocoes.html"))

    page = telegram.read("promocoes_teste", transport=httpx.MockTransport(handler))
    assert seen == ["https://t.me/s/promocoes_teste"]
    assert len(page.messages) == 5


def test_read_refuses_channel_without_public_preview(public_dns: None) -> None:
    """Canal privado, grupo ou nome que não existe: o Telegram manda para fora do /s/."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Redireciona /s/<nome> para /<nome>, como o Telegram faz.

        Args:
            request: Pedido recebido.

        Returns:
            302 para fora da prévia, depois a página comum.
        """
        if request.url.path.startswith("/s/"):
            return httpx.Response(302, headers={"location": "https://t.me/nao_existe"})
        return httpx.Response(200, text="<html></html>")

    with pytest.raises(ChannelError, match="prévia pública"):
        telegram.read("nao_existe", transport=httpx.MockTransport(handler))


def test_read_reports_telegram_out_of_the_air(public_dns: None) -> None:
    """Erro do Telegram ou da rede vira ChannelError com o motivo."""
    down = httpx.MockTransport(lambda request: httpx.Response(503, text="erro"))
    with pytest.raises(ChannelError, match="503"):
        telegram.read("promocoes_teste", transport=down)

    def offline(request: httpx.Request) -> httpx.Response:
        """Simula a rede fora do ar.

        Args:
            request: Pedido recebido.

        Raises:
            httpx.ConnectError: Sempre.
        """
        raise httpx.ConnectError("sem rede")

    with pytest.raises(ChannelError, match="sem rede"):
        telegram.read("promocoes_teste", transport=httpx.MockTransport(offline))


def test_message_without_number_and_non_web_links_are_skipped() -> None:
    """Bloco sem número de mensagem é pulado; link mailto: e tg: não é produto."""
    page = telegram.parse(
        '<div class="tgme_widget_message" data-post="canal/abc"></div>'
        '<div class="tgme_widget_message" data-post="canal/5">'
        '<div class="tgme_widget_message_bubble">'
        '<div class="tgme_widget_message_text"><a href="mailto:x@y.z">mail</a>'
        '<a href="tg://resolve?domain=x">app</a></div></div></div>',
        "canal",
    )
    assert [(m.id, m.links) for m in page.messages] == [(5, [])]
    assert page.title == "canal"  # sem cabeçalho: fica o nome


def test_only_the_first_three_lines_can_be_the_product_name() -> None:
    """Mensagem longa: só as 3 primeiras linhas com nome contam."""
    text = "\n".join(f"Produto numero {n} legal" for n in range(1, 6))
    assert telegram.title_lines(text) == [
        "Produto numero 1 legal",
        "Produto numero 2 legal",
        "Produto numero 3 legal",
    ]


def test_read_refuses_telegram_resolving_to_the_local_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Se o DNS mandar t.me para a rede local, a leitura é recusada (SSRF)."""

    def local(host: str, port: int, *args: object, **kwargs: object) -> list:
        """Resolve tudo para um IP da rede local.

        Args:
            host: Host (ignorado).
            port: Porta.
            *args: Ignorados.
            **kwargs: Ignorados.

        Returns:
            Um endereço IPv4 privado.
        """
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.10", port))]

    monkeypatch.setattr(socket, "getaddrinfo", local)
    with pytest.raises(ChannelError, match="internos"):
        telegram.read("promocoes_teste")
