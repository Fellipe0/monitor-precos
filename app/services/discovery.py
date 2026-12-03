"""Busca o mesmo produto nas fontes (SerpApi, Mercado Livre) e salva as ofertas."""

import logging
import re
import threading

from sqlmodel import Session, select

from app import db
from app.models import Condition, MatchStatus, Offer, PriceSnapshot, Product, ProductLink, utcnow
from app.services import pricing
from app.services.matching import GENERIC_WORDS, MatchResult, _clean_words, match, normalize
from app.sources import (
    canonical_url,
    ensure_store,
    find_store,
    load_product,
    mercadolivre,
    page_readable,
    serpapi_shopping,
)
from app.sources.base import Candidate, SourceDisabled
from app.sources.fetcher import FetchError

log = logging.getLogger(__name__)

SOURCES = {"serpapi": serpapi_shopping.search, "mercadolivre": mercadolivre.search}

# Menos palavras em comum que isso entre os nomes do produto: a busca ficaria genérica.
MIN_COMMON_WORDS = 4

_running: set[int] = set()
_running_lock = threading.Lock()


def is_running(product_id: int) -> bool:
    return product_id in _running


def reserve(product_id: int) -> bool:
    """Marca a descoberta como em andamento (a tela mostra "buscando ofertas…")."""
    with _running_lock:
        if product_id in _running:
            return False
        _running.add(product_id)
        return True


def run_reserved(product_id: int) -> None:
    """Tarefa em segundo plano do cadastro: descobre ofertas e calcula o valor médio."""
    try:
        with db.new_session() as session:
            product = session.get(Product, product_id)
            if product is not None:
                _discover(session, product)
                pricing.update_reference(session, product_id)
    except Exception:
        log.exception("Descoberta do produto %s falhou", product_id)
    finally:
        _running.discard(product_id)


def names(session: Session, product: Product) -> list:
    """O produto e os outros links dele: cada um tem title/brand/model/gtin."""
    links = session.exec(
        select(ProductLink).where(ProductLink.product_id == product.id).order_by(ProductLink.id)
    ).all()
    return [product, *links]


def best_match(variants: list, candidate) -> MatchResult:
    """O candidato vale se bater com qualquer um dos nomes do produto."""
    return max((match(v, candidate) for v in variants), key=lambda r: r.score)


def build_query(product) -> str:
    if product.brand and product.model:
        return f"{product.brand} {product.model}"
    words = [
        w for w in normalize(product.title).replace(",", " ").split() if w not in GENERIC_WORDS
    ]
    return " ".join(words[:12])


def _words(title: str) -> list[str]:
    """Palavras que importam no nome: sem genéricas, "80 litros" = "80l", "128 gb" = "128gb"."""
    norm = re.sub(r"(\d+(?:[.,]\d+)?)\s*(?:litros?|lts?)\b", r"\1l", normalize(title))
    return _clean_words(norm).split()


def search_queries(variants: list) -> list[str]:
    """Uma busca só, com as palavras que todos os nomes do produto têm em comum (o que todo
    vendedor escreve), na ordem do nome mais curto. Se sobrar pouco em comum (menos de
    MIN_COMMON_WORDS palavras, ou os nomes têm números/medidas e nenhum ficou), a busca seria
    genérica: busca cada nome."""
    queries = list(dict.fromkeys(build_query(v) for v in variants))
    if len(queries) == 1:
        return queries
    word_lists = [_words(v.title) for v in variants]
    shortest = min(word_lists, key=len)
    common = [w for w in dict.fromkeys(shortest) if all(w in words for words in word_lists)]
    lost_numbers = any(ch.isdigit() for w in shortest for ch in w) and not any(
        ch.isdigit() for w in common for ch in w
    )
    if len(common) < MIN_COMMON_WORDS or lost_numbers:
        return queries
    brand = normalize(variants[0].brand)
    if brand and brand not in common:
        common.insert(0, brand)
    return [" ".join(common[:12])]


def _condition(value: str) -> Condition:
    return Condition(value) if value in Condition.__members__ else Condition.new


def _reject(session: Session, offer: Offer | None, result: MatchResult) -> None:
    """Oferta salva antes que agora não bate (a comparação ficou mais rigorosa): sai das
    válidas em vez de continuar valendo."""
    if offer is not None:
        offer.match_status = MatchStatus.rejected
        offer.match_score = result.score
        session.add(offer)


def discover(session: Session, product_id: int) -> int:
    """Cria/atualiza ofertas do produto. Devolve quantas ofertas novas entraram."""
    product = session.get(Product, product_id)
    if product is None or not reserve(product_id):
        return 0
    try:
        return _discover(session, product)
    finally:
        _running.discard(product_id)


def _discover(session: Session, product: Product) -> int:
    variants = names(session, product)
    queries = search_queries(variants)
    candidates: dict[str, Candidate] = {}
    for query in queries:
        for source, search in SOURCES.items():
            try:
                for candidate in search(session, query):
                    candidate.url = canonical_url(candidate.url)
                    candidates.setdefault(candidate.url, candidate)
            except SourceDisabled as exc:
                log.info("Fonte %s desligada: %s", source, exc)
            except Exception:  # uma fonte com problema não para as outras
                log.exception("Fonte %s falhou ao buscar %r", source, query)

    offers = session.exec(select(Offer).where(Offer.product_id == product.id))
    existing = {canonical_url(o.url): o for o in offers}
    added = 0
    typical = None
    for candidate in candidates.values():
        if not candidate.url.startswith(("https://", "http://")):
            continue  # o link vai para um href na tela: nada de javascript: e afins
        store = find_store(session, candidate.url)
        if store is not None and not store.enabled:
            continue  # loja na lista negra: nem consulta nem mostra
        offer = existing.get(candidate.url)
        if offer and offer.match_status == MatchStatus.rejected:
            continue  # o usuário disse que não é o mesmo produto
        readable = store is not None and page_readable(store.adapter)  # loja nova: só a busca
        decided = offer is not None and offer.match_status == MatchStatus.confirmed
        result = None
        if not decided:
            result = best_match(variants, candidate)
            if result.status == "rejected":
                _reject(session, offer, result)
                continue
        # Faixa do Google só de um resultado que é o mesmo produto.
        typical = typical or candidate.typical_prices
        if decided and readable:
            continue  # confirmada e legível: o monitor de 6h cuida do preço

        data, error = None, None
        if readable:
            try:
                data = load_product(candidate.url, store.adapter)
            except FetchError as exc:
                error = str(exc)
            except Exception as exc:  # página fora do padrão: guarda o erro e segue
                log.info("Não deu para ler %s: %s", candidate.url, exc)
                error = str(exc)
            if data is not None and not decided:
                result = best_match(variants, data)  # com GTIN e título completo da loja
                if result.status == "rejected":
                    _reject(session, offer, result)
                    continue

        if offer is None:
            store = store or ensure_store(session, candidate.url, candidate.seller_name)
            offer = Offer(product_id=product.id, store_id=store.id, url=candidate.url, title="")
            added += 1
        if not decided:
            offer.title = (data.title if data else candidate.title)[:500]
            offer.seller_name = (data.seller_name if data else None) or candidate.seller_name
            offer.condition = _condition(data.condition if data else candidate.condition)
            offer.match_status = MatchStatus(result.status)
            offer.match_score = result.score
        offer.last_error = error
        if data is not None and data.price_cash is not None:
            price, price_card, in_stock, source = (
                data.price_cash,
                data.price_card,
                data.in_stock,
                "page",
            )
        else:  # loja que bloqueia (ou página que falhou): preço que a busca mostrou
            price, price_card, in_stock, source = (
                candidate.price,
                candidate.price_card,
                True,
                candidate.source,
            )
        if price is not None:
            offer.last_checked_at = utcnow()
            offer.price_source = source or "page"
        session.add(offer)
        session.flush()
        if price is not None:
            snapshot = PriceSnapshot(
                offer_id=offer.id, price_cash=price, price_card=price_card, in_stock=in_stock
            )
            offer.last_price = snapshot.price
            session.add(snapshot)
    if typical is not None:
        product.typical_price_low, product.typical_price_high = typical
        session.add(product)
    session.commit()
    log.info("Descoberta de %r: %d candidatos, %d ofertas novas", queries, len(candidates), added)
    return added


def match_reasons(variants: list, offer: Offer) -> list[str]:
    """Motivos do match para mostrar na tela de confirmação."""
    candidate = Candidate(title=offer.title, price=None, store_domain="", url="")
    return best_match(variants, candidate).reasons
