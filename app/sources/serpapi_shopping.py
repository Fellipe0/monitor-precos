"""Google Shopping via SerpApi: descobre ofertas do produto em várias lojas.

Os resultados do google_shopping não trazem mais o link da loja (só a página do Google). O link
final vem do google_immersive_product, chamado para UM resultado: ele lista as lojas que vendem
aquele produto e a faixa "O preço normalmente é de X–Y". Cada descoberta gasta até 2 buscas da
cota (busca repetida em 1h vem do cache da SerpApi e não conta).

O contador conta +1 antes de cada chamada (na dúvida, sobra cota) e depois é acertado com o uso
real da conta (account.json, que não gasta busca).

O preço que conta é pagando parcelado: parcela × número de parcelas (com juros, se a loja só
parcela com juros), sem cupom nem desconto à vista.
"""

import logging
import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlmodel import Session, select

from app.config import settings
from app.models import ApiUsage, Store, utcnow
from app.money import CENTS, parse_price
from app.sources import domain_matches, domain_of, site_domain
from app.sources.base import Candidate, SourceDisabled

log = logging.getLogger(__name__)

PROVIDER = "serpapi"
API_URL = "https://serpapi.com/search.json"
ACCOUNT_URL = "https://serpapi.com/account.json"


class QuotaExceededError(Exception):
    pass


def enabled() -> bool:
    return bool(settings.serpapi_key)


def _client() -> httpx.Client:
    return httpx.Client(timeout=30)


def _usage(session: Session) -> ApiUsage:
    year_month = utcnow().strftime("%Y-%m")
    usage = session.exec(
        select(ApiUsage).where(ApiUsage.provider == PROVIDER, ApiUsage.year_month == year_month)
    ).first()
    return usage or ApiUsage(provider=PROVIDER, year_month=year_month, count=0)


def usage_this_month(session: Session) -> int:
    return _usage(session).count


def _consume_quota(session: Session) -> None:
    usage = _usage(session)
    if usage.count >= settings.serpapi_monthly_limit:
        raise QuotaExceededError(
            f"Cota da SerpApi atingida ({usage.count}/{settings.serpapi_monthly_limit} no mês)."
        )
    usage.count += 1  # conta antes de chamar: na dúvida, sobra cota
    session.add(usage)
    session.commit()


def _call(session: Session, params: dict) -> dict:
    _consume_quota(session)
    with _client() as client:
        response = client.get(API_URL, params={**params, "api_key": settings.serpapi_key})
    response.raise_for_status()
    data = response.json()
    if data.get("error"):
        log.info("SerpApi respondeu sem resultados: %s", data["error"])
        return {}
    return data


def sync_usage(session: Session) -> int | None:
    """Acerta o contador do mês com o uso real da conta. Sem rede: fica a contagem local."""
    if not enabled():
        return None
    try:
        with _client() as client:
            response = client.get(ACCOUNT_URL, params={"api_key": settings.serpapi_key})
        response.raise_for_status()
        used = int(response.json()["this_month_usage"])
    except Exception as exc:
        log.info("Não deu para ler o uso real da SerpApi: %s", exc)
        return None
    usage = _usage(session)
    usage.count = used
    session.add(usage)
    session.commit()
    return used


def _unwrap_google(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname and "google." in parts.hostname and parts.path == "/url":
        return parse_qs(parts.query).get("q", parts.query.split("url=")[-1:])[0]
    return url


def _times(installment, months) -> Decimal | None:
    """Total pagando parcelado: parcela × número de parcelas."""
    value = parse_price(installment)
    return (value * int(months)).quantize(CENTS) if value is not None and months else None


def price_range(text: str | None) -> tuple[Decimal, Decimal] | None:
    """ "R$ 2.564-R$ 2.799" → (2564, 2799)."""
    prices = [p for p in (parse_price(part) for part in re.split(r"[-–]", text or "")) if p]
    return (min(prices), max(prices)) if prices else None


def _store_for(url: str, stores: list[Store]) -> Store | None:
    host = domain_of(url)
    return next((s for s in stores if domain_matches(host, s.domain)), None)


def _source_is_store(source: str, stores: list[Store]) -> bool:
    name = re.sub(r"[^a-z0-9]", "", source.lower())
    return any(s.domain.split(".")[0] in name for s in stores)


def search(session: Session, query: str) -> list[Candidate]:
    if not enabled():
        raise SourceDisabled("SERPAPI_KEY não configurada")
    stores = list(session.exec(select(Store)).all())
    data = _call(session, {"engine": "google_shopping", "q": query, "gl": "br", "hl": "pt-br"})
    results = data.get("shopping_results") or []

    found: dict[str, Candidate] = {}

    def add(url, title, price, price_card, thumbnail, seller, typical=None):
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

    for item in results:  # alguns resultados ainda trazem o link direto
        installment = item.get("installment") or {}
        add(
            item.get("link"),
            item.get("title", ""),
            item.get("extracted_price") or item.get("price"),
            _times(installment.get("extracted_price"), installment.get("period")),
            item.get("thumbnail"),
            item.get("source"),
        )

    with_token = [r for r in results if r.get("immersive_product_page_token")]
    pick = next(
        (
            r
            for r in with_token
            if r.get("multiple_sources") or _source_is_store(r.get("source", ""), stores)
        ),
        with_token[0] if with_token else None,
    )
    if pick is not None:
        try:
            page = _call(
                session,
                {
                    "engine": "google_immersive_product",
                    "page_token": pick["immersive_product_page_token"],
                    "more_stores": "true",
                },
            )
        except QuotaExceededError as exc:
            log.warning("%s Lojas do Google Shopping não consultadas.", exc)
            page = {}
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
    return list(found.values())
