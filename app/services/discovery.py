"""Busca o mesmo produto nas fontes (SerpApi, Mercado Livre) e salva as ofertas."""

import logging
import threading

from sqlmodel import Session, select

from app import db
from app.models import Condition, MatchStatus, Offer, PriceSnapshot, Product, utcnow
from app.services import pricing
from app.services.matching import GENERIC_WORDS, match, normalize
from app.sources import find_store, load_product, mercadolivre, serpapi_shopping
from app.sources.base import Candidate, SourceDisabled
from app.sources.fetcher import FetchError

log = logging.getLogger(__name__)

SOURCES = {"serpapi": serpapi_shopping.search, "mercadolivre": mercadolivre.search}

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
    """Tarefa em segundo plano do cadastro: descobre ofertas e calcula a referência."""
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


def build_query(product: Product) -> str:
    if product.brand and product.model:
        return f"{product.brand} {product.model}"
    words = [
        w for w in normalize(product.title).replace(",", " ").split() if w not in GENERIC_WORDS
    ]
    return " ".join(words[:12])


def _condition(value: str) -> Condition:
    return Condition(value) if value in Condition.__members__ else Condition.new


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
    query = build_query(product)
    candidates: dict[str, Candidate] = {}
    for name, search in SOURCES.items():
        try:
            for candidate in search(session, query):
                candidates.setdefault(candidate.url, candidate)
        except SourceDisabled as exc:
            log.info("Fonte %s desligada: %s", name, exc)
        except Exception:  # uma fonte com problema não para as outras
            log.exception("Fonte %s falhou ao buscar %r", name, query)

    existing = {o.url: o for o in session.exec(select(Offer).where(Offer.product_id == product.id))}
    added = 0
    for candidate in candidates.values():
        if not candidate.url.startswith(("https://", "http://")):
            continue  # o link vai para um href na tela: nada de javascript: e afins
        store = find_store(session, candidate.url)
        if store is None or not store.enabled:
            continue
        offer = existing.get(candidate.url)
        if offer and offer.match_status in (MatchStatus.confirmed, MatchStatus.rejected):
            continue  # o usuário já decidiu
        result = match(product, candidate)
        if result.status == "rejected":
            continue

        data, error = None, None
        try:
            data = load_product(candidate.url, store.adapter)
        except FetchError as exc:
            error = str(exc)
        except Exception as exc:  # página fora do padrão: guarda o erro e segue
            log.info("Não deu para ler %s: %s", candidate.url, exc)
            error = str(exc)
        if data is not None:
            result = match(product, data)  # com GTIN e título completo da própria loja
            if result.status == "rejected":
                continue

        if offer is None:
            offer = Offer(product_id=product.id, store_id=store.id, url=candidate.url, title="")
            added += 1
        offer.title = (data.title if data else candidate.title)[:500]
        offer.seller_name = (data.seller_name if data else None) or candidate.seller_name
        offer.condition = _condition(data.condition if data else candidate.condition)
        offer.match_status = MatchStatus(result.status)
        offer.match_score = result.score
        offer.last_error = error
        price = data.price_cash if data else None
        if price is not None:
            offer.last_price = price
            offer.last_checked_at = utcnow()
        session.add(offer)
        session.flush()
        if price is not None:
            session.add(
                PriceSnapshot(
                    offer_id=offer.id,
                    price_cash=price,
                    price_card=data.price_card,
                    in_stock=data.in_stock,
                )
            )
    session.commit()
    log.info("Descoberta de %r: %d candidatos, %d ofertas novas", query, len(candidates), added)
    return added


def match_reasons(product: Product, offer: Offer) -> list[str]:
    """Motivos do match para mostrar na tela de confirmação."""
    return match(product, Candidate(title=offer.title, price=None, store_domain="", url="")).reasons
