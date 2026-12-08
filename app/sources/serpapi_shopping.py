"""Google Shopping via SerpApi: descobre ofertas do produto em várias lojas.

Os resultados do google_shopping não trazem mais o link da loja (só a página do Google). O link
final vem do google_immersive_product, chamado para cada produto da lista que a descoberta
escolhe (kit ou não, até 5 no cadastro e 1 na busca semanal): ele lista as lojas que vendem
aquele produto e a faixa "O preço normalmente é de X–Y". Cada produto aberto gasta 1 busca da
cota, além da busca da lista (busca repetida em 1h vem do cache da SerpApi e não conta).

Várias chaves (contas) podem ser cadastradas no app: a busca usa a primeira até acabar a cota
do mês (SERPAPI_MONTHLY_LIMIT por chave) e passa para a próxima. O contador de cada chave conta
+1 antes de cada chamada (na dúvida, sobra cota) e depois é acertado com o uso real da conta
(account.json, que não gasta busca).

O preço que conta é pagando parcelado: parcela × número de parcelas (com juros, se a loja só
parcela com juros), sem cupom nem desconto à vista.
"""

import logging
import re
from decimal import Decimal
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlmodel import Session, col, delete, select

from app.config import settings
from app.models import ApiUsage, SerpApiKey, Store, utcnow
from app.money import CENTS, parse_price
from app.sources import canonical_url, domain_matches, domain_of, site_domain
from app.sources.base import Candidate, SourceDisabled

log = logging.getLogger(__name__)

PROVIDER = "serpapi"
API_URL = "https://serpapi.com/search.json"
ACCOUNT_URL = "https://serpapi.com/account.json"
KEY_FORMAT = re.compile(r"[A-Za-z0-9_-]{16,128}")


class QuotaExceededError(Exception):
    pass


class InvalidKeyError(ValueError):
    """Chave fora do formato, repetida ou recusada pela SerpApi. A mensagem vai para a tela."""


def keys(session: Session) -> list[SerpApiKey]:
    """Na ordem de uso: a primeira cadastrada primeiro."""
    return list(session.exec(select(SerpApiKey).order_by(SerpApiKey.id)).all())


def enabled(session: Session) -> bool:
    return session.exec(select(SerpApiKey.id)).first() is not None


def monthly_limit(session: Session) -> int:
    """A cota do mês soma a de todas as chaves."""
    return settings.serpapi_monthly_limit * len(keys(session))


def _client() -> httpx.Client:
    return httpx.Client(timeout=30)


def _usage(session: Session, key: SerpApiKey) -> ApiUsage:
    year_month = utcnow().strftime("%Y-%m")
    provider = f"{PROVIDER}:{key.id}"
    usage = session.exec(
        select(ApiUsage).where(ApiUsage.provider == provider, ApiUsage.year_month == year_month)
    ).first()
    return usage or ApiUsage(provider=provider, year_month=year_month, count=0)


def _set_usage(session: Session, key: SerpApiKey, count: int) -> None:
    usage = _usage(session, key)
    usage.count = count
    session.add(usage)
    session.commit()


def usage_this_month(session: Session) -> int:
    return sum(_usage(session, key).count for key in keys(session))


def key_status(session: Session) -> list[dict]:
    """Cada chave com o uso do mês e a situação: em uso, esgotada ou na fila."""
    rows, current = [], None
    for key in keys(session):
        used = _usage(session, key).count
        if used >= settings.serpapi_monthly_limit:
            state = "esgotada"
        elif current is None:
            state = current = "em uso"
        else:
            state = "na fila"
        rows.append({"key": key, "used": used, "state": state})
    return rows


def _consume_quota(session: Session) -> SerpApiKey:
    """Conta +1 na primeira chave com cota no mês e devolve essa chave."""
    for key in keys(session):
        usage = _usage(session, key)
        if usage.count < settings.serpapi_monthly_limit:
            usage.count += 1  # conta antes de chamar: na dúvida, sobra cota
            session.add(usage)
            session.commit()
            return key
    raise QuotaExceededError(
        f"Cota da SerpApi atingida ({usage_this_month(session)}/{monthly_limit(session)} no mês)."
    )


def _call(session: Session, params: dict) -> dict:
    while True:  # termina: cada volta usa uma chave com cota ou esgota uma
        key = _consume_quota(session)
        with _client() as client:
            response = client.get(API_URL, params={**params, "api_key": key.key})
        if response.status_code in (401, 429):
            # 429: a conta desta chave acabou as buscas do mês; 401: chave recusada.
            log.warning(
                "SerpApi recusou a chave terminada em %s (HTTP %s): passando para a próxima.",
                key.key[-4:],
                response.status_code,
            )
            _set_usage(session, key, settings.serpapi_monthly_limit)
            continue
        response.raise_for_status()
        data = response.json()
        if data.get("error"):
            log.info("SerpApi respondeu sem resultados: %s", data["error"])
            return {}
        return data


def account_usage(api_key: str) -> int:
    """Buscas usadas no mês pela conta desta chave (account.json não gasta busca)."""
    with _client() as client:
        response = client.get(ACCOUNT_URL, params={"api_key": api_key})
    response.raise_for_status()
    data = response.json()
    used = int(data["this_month_usage"])
    if data.get("total_searches_left") == 0:  # a conta acabou antes do limite do app
        used = max(used, settings.serpapi_monthly_limit)
    return used


def sync_usage(session: Session) -> int | None:
    """Acerta o contador de cada chave com o uso real da conta. Sem rede: fica a contagem local."""
    synced = False
    for key in keys(session):
        try:
            _set_usage(session, key, account_usage(key.key))
            synced = True
        except Exception as exc:
            log.info("Não deu para ler o uso real da chave terminada em %s: %s", key.key[-4:], exc)
    return usage_this_month(session) if synced else None


def _check_key(session: Session, value: str, editing: SerpApiKey | None = None) -> tuple:
    """Confere a chave na SerpApi. Devolve a chave limpa e o uso do mês (None: sem rede)."""
    value = value.strip()
    if not KEY_FORMAT.fullmatch(value):
        raise InvalidKeyError("Isso não parece uma chave da SerpApi. Cole só a chave, sem espaços.")
    same = session.exec(select(SerpApiKey).where(SerpApiKey.key == value)).first()
    if same is not None and same is not editing:
        raise InvalidKeyError("Essa chave já está na lista.")
    try:
        return value, account_usage(value)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise InvalidKeyError(
                "A SerpApi recusou essa chave. Confira se copiou a chave inteira."
            ) from exc
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.info("Não deu para conferir a chave da SerpApi agora: %s", exc)
    return value, None


def add_key(session: Session, value: str) -> bool:
    """Cadastra a chave no fim da fila. Devolve se deu para conferir a chave na SerpApi."""
    value, used = _check_key(session, value)
    key = SerpApiKey(key=value)
    session.add(key)
    session.commit()
    session.refresh(key)
    if used is not None:
        _set_usage(session, key, used)
    return used is not None


def replace_key(session: Session, key: SerpApiKey, value: str) -> bool:
    """Troca a chave mantendo o lugar na fila. Devolve se deu para conferir na SerpApi."""
    value, used = _check_key(session, value, editing=key)
    key.key = value
    session.add(key)
    session.commit()
    if used is not None:
        _set_usage(session, key, used)
    return used is not None


def remove_key(session: Session, key: SerpApiKey) -> None:
    # O id pode ser reaproveitado por uma chave nova: a contagem desta sai junto.
    session.exec(delete(ApiUsage).where(col(ApiUsage.provider) == f"{PROVIDER}:{key.id}"))
    session.delete(key)
    session.commit()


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


class Card(NamedTuple):
    """Produto da lista do Google Shopping, antes de abrir: nome, loja mostrada e se tem mais
    lojas."""

    title: str
    source: str
    several: bool


def search(session: Session, query: str, choose=None) -> list[Candidate]:
    """Ofertas do Google Shopping. `choose(cards)` diz quais produtos (Card) abrir para ver as
    lojas, pela posição na lista; sem ele, abre um. Produto da lista sem link vem no fim com
    `url` vazio: só o nome da loja (`seller_name`) e o preço."""
    if not enabled(session):
        raise SourceDisabled("Nenhuma chave da SerpApi cadastrada")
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
    """Preço de uma página de loja que o app não abre, pelo resultado dela na busca comum do
    Google ("nome site:loja"): gasta 1 busca. None se o Google não mostra a página com preço."""
    if not enabled(session):
        return None
    query = f"{title} site:{site_domain(url)}"
    data = _call(session, {"engine": "google", "q": query, "gl": "br", "hl": "pt-br"})
    wanted = canonical_url(url)
    for result in data.get("organic_results") or []:
        if canonical_url(result.get("link") or "") == wanted:
            return _snippet_price(result)
    return None
