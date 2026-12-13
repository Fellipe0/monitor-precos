"""Canais públicos do Telegram: lê a prévia t.me/s/<canal>, sem conta e sem chave.

A prévia mostra as últimas ~20 mensagens de um canal público. Grupos e canais privados não
têm prévia e ficam de fora. Daqui saem as mensagens com texto, links e data; o que fazer
com elas fica em app/services/telegram.py.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.money import parse_price
from app.sources import fetcher

PREVIEW = "https://t.me/s/{name}"
# Domínios do próprio Telegram: link para eles é convite ou outro canal, não produto.
TELEGRAM_HOSTS = {"t.me", "telegram.me", "telegram.dog", "telegram.org", "telesco.pe"}
# Nome de usuário do Telegram: 5 a 32 caracteres, começa com letra; sem diferença de caixa.
NAME = re.compile(r"^[a-z][a-z0-9_]{4,31}$")
BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
AMOUNT = r"(\d[\d.]*(?:,\d{1,2})?)"
PRICE = re.compile(r"R\$\s*" + AMOUNT)
# "10x de R$ 259,90", "12x R$ 25": parcelas.
INSTALLMENT = re.compile(r"(\d{1,2})\s*x\s*(?:de\s+)?R\$\s*" + AMOUNT, re.IGNORECASE)
# "De R$ 3.299 por R$ 2.399": o primeiro é o preço antigo.
OLD_PRICE = re.compile(r"\bde\s*:?\s*R\$\s*" + AMOUNT, re.IGNORECASE)
# Linha que não é o nome do produto: link, preço, cupom ou menção a outro canal.
NOT_TITLE = re.compile(r"https?://|R\$|\bcupo[mn]s?\b|^@", re.IGNORECASE)
LEADING_SYMBOLS = re.compile(r"^[\W_]+")
WORD = re.compile(r"[^\W\d_]{2,}")
TITLE_LINES = 3


class ChannelError(Exception):
    """Canal inválido, sem prévia pública ou que não deu para ler."""


@dataclass
class Message:
    """Uma mensagem do canal.

    Attributes:
        id: Número da mensagem no canal (cresce a cada mensagem nova).
        url: Link da mensagem (t.me/<canal>/<id>).
        text: Texto, com uma linha por quebra de linha da mensagem.
        links: Links de fora do Telegram, na ordem em que aparecem, sem repetir.
        posted_at: Quando foi publicada.
    """

    id: int
    url: str
    text: str = ""
    links: list[str] = field(default_factory=list)
    posted_at: datetime | None = None


@dataclass
class ChannelPage:
    """A prévia de um canal.

    Attributes:
        name: Nome do canal (sem @).
        title: Nome que o canal mostra.
        messages: Mensagens da prévia, da mais antiga para a mais nova.
    """

    name: str
    title: str
    messages: list[Message]


def channel_name(text: str) -> str:
    """Tira o nome do canal do que a pessoa digitou.

    Aceita "nome", "@nome" e links t.me/nome, t.me/s/nome ou t.me/nome/123.

    Args:
        text: O que a pessoa digitou ou colou.

    Returns:
        O nome do canal, em minúsculas e sem @.

    Raises:
        ChannelError: Link de convite (privado), de outro site ou nome inválido.
    """
    raw = (text or "").strip().removeprefix("@")
    if "/" in raw or "." in raw:
        parts = urlsplit(raw if "://" in raw else f"https://{raw}")
        if (parts.hostname or "").removeprefix("www.") not in TELEGRAM_HOSTS:
            raise ChannelError("Use o nome do canal (@nome) ou um link t.me/nome.")
        segments = [s for s in parts.path.split("/") if s]
        if segments[:1] == ["s"]:
            segments = segments[1:]
        raw = segments[0] if segments else ""
        if raw.startswith("+") or raw == "joinchat":
            raise ChannelError(
                "Link de convite é de grupo ou canal privado: o app só lê canais públicos."
            )
    name = raw.lower()
    if not NAME.match(name):
        raise ChannelError(
            "Nome de canal inválido: são de 5 a 32 letras, números ou _, começando por letra."
        )
    return name


def _product_link(href: str | None) -> bool:
    """Diz se o link pode ser de um produto (http/https e fora do Telegram).

    Args:
        href: Link da mensagem.

    Returns:
        True se vale a pena seguir o link.
    """
    if not href or not href.startswith(("https://", "http://")):
        return False
    return (urlsplit(href).hostname or "").removeprefix("www.") not in TELEGRAM_HOSTS


def _clean_text(text: str) -> str:
    """Tira espaços sobrando de cada linha do texto da mensagem.

    Args:
        text: Texto extraído do HTML.

    Returns:
        O texto limpo.
    """
    lines = [" ".join(line.replace("\xa0", " ").split()) for line in text.splitlines()]
    return "\n".join(lines).strip()


def parse(html: str, name: str) -> ChannelPage:
    """Lê as mensagens da prévia do canal.

    Args:
        html: HTML de t.me/s/<canal>.
        name: Nome do canal.

    Returns:
        O canal e as mensagens, da mais antiga para a mais nova.
    """
    tree = HTMLParser(BR.sub("\n", html))
    title_node = tree.css_first(".tgme_channel_info_header_title") or tree.css_first(
        ".tgme_header_title"
    )
    title = title_node.text(strip=True) if title_node else ""
    messages = []
    for node in tree.css(".tgme_widget_message[data-post]"):
        number = (node.attributes.get("data-post") or "").rpartition("/")[2]
        if not number.isdigit():
            continue
        # Só o texto da própria mensagem: o da mensagem respondida fica fora do balão.
        text_node = node.css_first(".tgme_widget_message_bubble > .tgme_widget_message_text")
        anchors = text_node.css("a[href]") if text_node else []
        anchors += node.css("a.tgme_widget_message_link_preview[href]")
        links: list[str] = []
        for anchor in anchors:
            href = anchor.attributes.get("href")
            if _product_link(href) and href not in links:
                links.append(href)
        time_node = node.css_first("time[datetime]")
        posted = time_node.attributes.get("datetime") if time_node else None
        messages.append(
            Message(
                id=int(number),
                url=f"https://t.me/{name}/{number}",
                text=_clean_text(text_node.text(deep=True)) if text_node else "",
                links=links,
                posted_at=datetime.fromisoformat(posted) if posted else None,
            )
        )
    messages.sort(key=lambda m: m.id)
    return ChannelPage(name=name, title=title or name, messages=messages)


def read(name: str, transport: httpx.BaseTransport | None = None) -> ChannelPage:
    """Lê a prévia pública do canal no Telegram.

    Args:
        name: Nome do canal (de channel_name).
        transport: Transporte HTTP; trocado nos testes.

    Returns:
        O canal e as mensagens.

    Raises:
        ChannelError: O canal não tem prévia pública ou o Telegram não respondeu.
    """
    try:
        page = fetcher.fetch_html(PREVIEW.format(name=name), transport)
    except fetcher.InvalidUrlError as exc:
        raise ChannelError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise ChannelError(f"Não deu para ler o Telegram: {exc}") from exc
    if not urlsplit(page.final_url).path.startswith("/s/"):
        # O Telegram manda /s/<nome> para /<nome> quando não há prévia.
        raise ChannelError(
            f"O canal @{name} não existe ou não tem prévia pública (t.me/s/{name}). "
            "Grupos e canais privados não têm."
        )
    if page.status != 200:
        raise ChannelError(f"O Telegram respondeu HTTP {page.status}.")
    return parse(page.html, name)


def title_lines(text: str) -> list[str]:
    """Linhas da mensagem que podem ser o nome do produto, na ordem.

    Pula linhas de link, preço, cupom e menção, e as que não têm duas palavras. Tira
    emojis e símbolos do começo da linha.

    Args:
        text: Texto da mensagem.

    Returns:
        Até 3 linhas candidatas.
    """
    lines = []
    for line in text.splitlines():
        line = LEADING_SYMBOLS.sub("", line).strip()
        if not line or NOT_TITLE.search(line) or len(WORD.findall(line)) < 2:
            continue
        lines.append(line[:200])
        if len(lines) == TITLE_LINES:
            break
    return lines


def message_title(text: str) -> str | None:
    """Nome do produto na mensagem: a primeira linha que não é preço, link ou cupom.

    Args:
        text: Texto da mensagem.

    Returns:
        O nome, ou None se a mensagem não tem.
    """
    lines = title_lines(text)
    return lines[0] if lines else None


def message_prices(text: str) -> tuple[Decimal | None, Decimal | None]:
    """Preços que a mensagem anuncia.

    O preço antigo ("De R$ X por...") fica de fora. O parcelado ("10x de R$ Y") vira o total;
    sem preço à vista, o total vale também como preço à vista.

    Args:
        text: Texto da mensagem.

    Returns:
        (preço à vista, total parcelado); None no que a mensagem não diz.
    """
    card = None
    for count, amount in INSTALLMENT.findall(text):
        each = parse_price(f"R$ {amount}")
        if each is not None and int(count) > 0:
            card = each * int(count)
            break
    rest = OLD_PRICE.sub(" ", INSTALLMENT.sub(" ", text))
    prices = [p for p in (parse_price(f"R$ {a}") for a in PRICE.findall(rest)) if p is not None]
    cash = min(prices) if prices else card
    return cash, card
