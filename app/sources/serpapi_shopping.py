"""Google Shopping via SerpApi: descobre ofertas do produto em várias lojas.

Os resultados do google_shopping não trazem mais o link da loja (só a página do Google). O link
final vem do google_immersive_product, chamado para UM resultado: ele lista as lojas que vendem
aquele produto. Cada descoberta gasta 2 buscas da cota.
"""

import logging
import re
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlmodel import Session, select

from app.config import settings
from app.models import ApiUsage, Store, utcnow
from app.money import parse_price
from app.sources import domain_matches, domain_of
from app.sources.base import Candidate, SourceDisabled

log = logging.getLogger(__name__)

PROVIDER = "serpapi"
API_URL = "https://serpapi.com/search.json"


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


def _unwrap_google(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname and "google." in parts.hostname and parts.path == "/url":
        return parse_qs(parts.query).get("q", parts.query.split("url=")[-1:])[0]
    return url


def _store_for(url: str, stores: list[Store]) -> Store | None:
    host = domain_of(url)
    return next((s for s in stores if domain_matches(host, s.domain)), None)


def _source_is_store(source: str, stores: list[Store]) -> bool:
    name = re.sub(r"[^a-z0-9]", "", source.lower())
    return any(s.domain.split(".")[0] in name for s in stores)


def search(session: Session, query: str) -> list[Candidate]:
    if not enabled():
        raise SourceDisabled("SERPAPI_KEY não configurada")
    stores = list(session.exec(select(Store).where(Store.enabled)).all())
    data = _call(session, {"engine": "google_shopping", "q": query, "gl": "br", "hl": "pt-br"})
    results = data.get("shopping_results") or []

    found: dict[str, Candidate] = {}

    def add(url: str | None, title: str, price, thumbnail: str | None, seller: str | None):
        if not url:
            return
        url = _unwrap_google(url)
        store = _store_for(url, stores)
        if store is None or url in found:
            return
        found[url] = Candidate(
            title=title,
            price=parse_price(price),
            store_domain=store.domain,
            url=url,
            thumbnail=thumbnail,
            source=PROVIDER,
            seller_name=seller,
        )

    for item in results:  # alguns resultados ainda trazem o link direto
        add(
            item.get("link"),
            item.get("title", ""),
            item.get("extracted_price") or item.get("price"),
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
        for offer in (page.get("product_results") or {}).get("stores") or []:
            add(
                offer.get("link"),
                offer.get("title") or pick.get("title", ""),
                offer.get("extracted_price") or offer.get("price"),
                pick.get("thumbnail"),
                offer.get("name"),
            )
    return list(found.values())
