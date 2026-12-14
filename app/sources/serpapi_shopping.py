"""Google Shopping via SerpApi: descobre ofertas do produto em várias lojas.

Os resultados do google_shopping não trazem mais o link da loja (só a página do Google). O link
final vem do google_immersive_product, chamado para cada produto da lista que a descoberta
escolhe (kit ou não, até 5 no cadastro e 1 na busca semanal): ele lista as lojas que vendem
aquele produto e a faixa "O preço normalmente é de X–Y". Cada produto aberto gasta 1 busca da
cota, além da busca da lista (busca repetida em 1h vem do cache da SerpApi e não conta).

As chaves e a cota do mês ficam em app/sources/serpapi.py, dividida com o Google Voos.

O preço que conta é pagando parcelado: parcela × número de parcelas (com juros, se a loja só
parcela com juros), sem cupom nem desconto à vista.
"""

import logging
import re
from decimal import Decimal
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from sqlmodel import Session, select

from app.models import Store
from app.money import CENTS, parse_price
from app.sources import canonical_url, domain_matches, domain_of, serpapi, site_domain
from app.sources.base import Candidate, SourceDisabled
from app.sources.serpapi import PROVIDER, QuotaExceededError, enabled, sync_usage

log = logging.getLogger(__name__)


def _unwrap_google(url: str) -> str:
    """Tira o link da loja de dentro de um redirecionamento do Google (/url?q=...).

    Args:
        url: Link do resultado.

    Returns:
        O link da loja, ou o próprio `url` se não for redirecionamento.
    """
    parts = urlsplit(url)
    if parts.hostname and "google." in parts.hostname and parts.path == "/url":
        return parse_qs(parts.query).get("q", parts.query.split("url=")[-1:])[0]
    return url


def _times(installment, months) -> Decimal | None:
    """Total pagando parcelado: parcela × número de parcelas.

    Args:
        installment: Valor da parcela.
        months: Número de parcelas.

    Returns:
        O total, ou None sem parcela ou sem número de parcelas.
    """
    value = parse_price(installment)
    return (value * int(months)).quantize(CENTS) if value is not None and months else None


def price_range(text: str | None) -> tuple[Decimal, Decimal] | None:
    """Lê a faixa de preço do Google: "R$ 2.564-R$ 2.799" → (2564, 2799).

    Args:
        text: Texto da faixa.

    Returns:
        (menor, maior), ou None se não houver preço.
    """
    prices = [p for p in (parse_price(part) for part in re.split(r"[-–]", text or "")) if p]
    return (min(prices), max(prices)) if prices else None


def _store_for(url: str, stores: list[Store]) -> Store | None:
    """Loja cadastrada do link.

    Args:
        url: Link da oferta.
        stores: Lojas cadastradas.

    Returns:
        A loja, ou None.
    """
    host = domain_of(url)
    return next((s for s in stores if domain_matches(host, s.domain)), None)


def _source_is_store(source: str, stores: list[Store]) -> bool:
    """Diz se o nome da loja mostrado pelo Google é de uma loja cadastrada.

    Args:
        source: Nome da loja no resultado do Google.
        stores: Lojas cadastradas.

    Returns:
        True se o nome contém o domínio de alguma loja.
    """
    name = re.sub(r"[^a-z0-9]", "", source.lower())
    return any(s.domain.split(".")[0] in name for s in stores)


class Card(NamedTuple):
    """Produto da lista do Google Shopping, antes de abrir.

    Attributes:
        title: Nome do produto.
        source: Loja mostrada na lista.
        several: Se o produto tem mais lojas.
    """

    title: str
    source: str
    several: bool


def search(session: Session, query: str, choose=None) -> list[Candidate]:
    """Busca ofertas no Google Shopping.

    `choose(cards)` diz quais produtos (Card) abrir para ver as lojas, pela posição na
    lista; sem ele, abre um. Produto da lista sem link vem no fim com `url` vazio: só o
    nome da loja (`seller_name`) e o preço.

    Args:
        session: Sessão do banco.
        query: Termos da busca.
        choose: Função que recebe os Cards e devolve as posições a abrir.

    Returns:
        As ofertas encontradas, sem as de lojas bloqueadas.

    Raises:
        SourceDisabled: Nenhuma chave da SerpApi cadastrada.
        QuotaExceededError: Sem cota para a busca da lista.
        httpx.HTTPStatusError: A API respondeu com erro.
    """
    if not enabled(session):
        raise SourceDisabled("Nenhuma chave da SerpApi cadastrada")
    stores = list(session.exec(select(Store)).all())
    data = serpapi.call(
        session, {"engine": "google_shopping", "q": query, "gl": "br", "hl": "pt-br"}
    )
    results = data.get("shopping_results") or []

    found: dict[str, Candidate] = {}

    def add(url, title, price, price_card, thumbnail, seller, typical=None):
        """Guarda uma oferta com link, sem repetir e sem lojas bloqueadas.

        Args:
            url: Link da oferta.
            title: Nome do anúncio.
            price: Preço anunciado.
            price_card: Total parcelado.
            thumbnail: Link da miniatura.
            seller: Nome da loja ou vendedor.
            typical: Faixa de preço típica do Google.
        """
        if not url:
            return
        url = _unwrap_google(url)
        store = _store_for(url, stores)
        if (store is not None and not store.enabled) or url in found:
            return  # loja na lista negra
        found[url] = Candidate(
            title=title,
            price=parse_price(price),
            price_card=price_card,
            typical_prices=typical,
            store_domain=store.domain if store else site_domain(url),
            url=url,
            thumbnail=thumbnail,
            source=PROVIDER,
            seller_name=seller,
        )

    listed: list[Candidate] = []
    for item in results:  # alguns resultados ainda trazem o link direto
        installment = item.get("installment") or {}
        price = item.get("extracted_price") or item.get("price")
        price_card = _times(installment.get("extracted_price"), installment.get("period"))
        if item.get("link"):
            add(item["link"], item.get("title", ""), price, price_card, item.get("thumbnail"),
                item.get("source"))  # fmt: skip
        elif item.get("source"):  # sem link: a descoberta usa loja e preço na oferta que já tem
            listed.append(
                Candidate(
                    title=item.get("title", ""),
                    price=parse_price(price),
                    price_card=price_card,
                    store_domain="",
                    url="",
                    source=PROVIDER,
                    seller_name=item["source"],
                )
            )

    with_token = [r for r in results if r.get("immersive_product_page_token")]
    if choose is not None and with_token:
        cards = [
            Card(r.get("title", ""), r.get("source", ""), bool(r.get("multiple_sources")))
            for r in with_token
        ]
        picks = [with_token[i] for i in choose(cards)]
    else:
        pick = next(
            (
                r
                for r in with_token
                if r.get("multiple_sources") or _source_is_store(r.get("source", ""), stores)
            ),
            with_token[0] if with_token else None,
        )
        picks = [pick] if pick is not None else []
    for pick in picks:
        log.info("Lojas do produto do Google Shopping %r", pick.get("title"))
        try:
            page = serpapi.call(
                session,
                {
                    "engine": "google_immersive_product",
                    "page_token": pick["immersive_product_page_token"],
                    "more_stores": "true",
                },
            )
        except QuotaExceededError as exc:
            log.warning("%s Lojas do Google Shopping não consultadas.", exc)
            break
        product = page.get("product_results") or {}
        typical = price_range(product.get("price_range"))
        for offer in product.get("stores") or []:
            # Com "monthly_payment_duration", "price" é a PARCELA (10x de R$ 231,90); sem ele, é
            # o preço anunciado. "extracted_total" é o preço com cupom e frete.
            months = offer.get("monthly_payment_duration")
            add(
                offer.get("link"),
                offer.get("title") or pick.get("title", ""),
                offer.get("extracted_total") or offer.get("extracted_price"),
                _times(offer.get("extracted_price"), months)
                if months
                else parse_price(offer.get("extracted_price")),
                pick.get("thumbnail"),
                offer.get("name"),
                typical,
            )
    sync_usage(session)
    return list(found.values()) + listed


def _snippet_price(result: dict) -> Decimal | None:
    """Preço que o Google mostra embaixo do resultado (dados de produto da própria página)."""
    for where in ("top", "bottom"):
        part = (result.get("rich_snippet") or {}).get(where) or {}
        price = parse_price((part.get("detected_extensions") or {}).get("price"))
        if price:
            return price.quantize(CENTS)
        for text in part.get("extensions") or []:
            if "R$" in str(text) and (price := parse_price(text)):
                return price.quantize(CENTS)
    return None


def link_price(session: Session, url: str, title: str) -> Decimal | None:
    """Preço de uma página de loja que o app não abre, pelo resultado na busca do Google.

    Busca "nome site:loja" na busca comum do Google e gasta 1 busca da SerpApi.

    Args:
        session: Sessão do banco.
        url: Link da página na loja.
        title: Nome do produto.

    Returns:
        O preço mostrado no resultado, ou None se o Google não mostra a página com preço.
    """
    if not enabled(session):
        return None
    query = f"{title} site:{site_domain(url)}"
    data = serpapi.call(session, {"engine": "google", "q": query, "gl": "br", "hl": "pt-br"})
    wanted = canonical_url(url)
    for result in data.get("organic_results") or []:
        if canonical_url(result.get("link") or "") == wanted:
            return _snippet_price(result)
    return None
