"""Busca o mesmo produto nas fontes (SerpApi, Mercado Livre) e salva as ofertas."""

import logging
import re
import threading

from rapidfuzz import fuzz
from sqlmodel import Session, col, select

from app import db
from app.models import (
    VALID_MATCH,
    Condition,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductLink,
    Store,
    utcnow,
)
from app.money import brl
from app.services import pricing
from app.services.matching import (
    GENERIC_WORDS,
    MatchResult,
    match,
    normalize,
    pack_size,
    product_facts,
    words,
)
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
from app.sources.serpapi_shopping import link_price

log = logging.getLogger(__name__)

SOURCES = {"serpapi": serpapi_shopping.search, "mercadolivre": mercadolivre.search}

# Menos palavras em comum que isso entre os nomes do produto: a busca ficaria genérica.
MIN_COMMON_WORDS = 4
# Produtos do Google Shopping abertos para ver as lojas, cada um gasta 1 busca da SerpApi.
CARDS_FULL = 5  # cadastro, link novo e "Buscar ofertas"
CARDS_WEEKLY = 1  # busca semanal

_running: set[int] = set()
_running_lock = threading.Lock()


def is_running(product_id: int) -> bool:
    """Diz se há uma busca de ofertas em andamento para o produto.

    Args:
        product_id: Id do produto.

    Returns:
        True durante a busca (a tela mostra "buscando ofertas…").
    """
    return product_id in _running


def reserve(product_id: int) -> bool:
    """Marca a busca de ofertas como em andamento.

    Args:
        product_id: Id do produto.

    Returns:
        False se já havia uma busca em andamento para o produto.
    """
    with _running_lock:
        if product_id in _running:
            return False
        _running.add(product_id)
        return True


def run_reserved(product_id: int) -> None:
    """Tarefa em segundo plano do cadastro: descobre ofertas e calcula o valor médio.

    Erros vão para o log; no fim, a reserva é liberada.

    Args:
        product_id: Id do produto, já reservado com reserve().
    """
    try:
        with db.new_session() as session:
            product = session.get(Product, product_id)
            if product is not None:
                _discover(session, product, CARDS_FULL)
                pricing.update_reference(session, product_id)
    except Exception:
        log.exception("Descoberta do produto %s falhou", product_id)
    finally:
        _running.discard(product_id)


def names(session: Session, product: Product) -> list:
    """O produto e os outros links dele: cada um tem title/brand/model/gtin.

    Args:
        session: Sessão do banco.
        product: Produto.

    Returns:
        O produto seguido dos links, na ordem em que foram adicionados.
    """
    links = session.exec(
        select(ProductLink).where(ProductLink.product_id == product.id).order_by(ProductLink.id)
    ).all()
    return [product, *links]


def best_match(variants: list, candidate) -> MatchResult:
    """Compara o candidato com todos os nomes do produto.

    O candidato vale se bater com qualquer um dos nomes, sem contrariar o que os nomes
    dizem juntos (voltagem, cor, capacidade…).

    Args:
        variants: O produto e os links dele.
        candidate: Oferta ou anúncio a comparar.

    Returns:
        O resultado de maior nota.
    """
    facts = product_facts(variants)
    return max((match(v, candidate, facts) for v in variants), key=lambda r: r.score)


def _named(title: str) -> Candidate:
    """Candidato só com o nome: oferta já salva ou produto da lista do Google.

    Args:
        title: Nome.

    Returns:
        O candidato sem preço, loja nem link.
    """
    return Candidate(title=title, price=None, store_domain="", url="")


def build_query(product) -> str:
    """Termos da busca de um nome.

    Minúsculas, sem acento e com hífen/símbolo virando espaço ("TP-Link" = "tp link"),
    cada palavra uma vez. Com marca e modelo, busca só por eles.

    Args:
        product: Produto ou link (title, brand, model).

    Returns:
        Os termos, separados por espaço (até 12 palavras).
    """
    if product.brand and product.model:
        return " ".join(dict.fromkeys(normalize(f"{product.brand} {product.model}").split()))
    words = [
        w for w in normalize(product.title).replace(",", " ").split() if w not in GENERIC_WORDS
    ]
    return " ".join(list(dict.fromkeys(words))[:12])


def search_queries(variants: list) -> list[str]:
    """Buscas para os nomes do produto.

    Uma busca só, com as palavras que todos os nomes têm em comum (o que todo vendedor
    escreve), na ordem do nome mais curto. Se sobrar pouco em comum (menos de
    MIN_COMMON_WORDS palavras, ou os nomes têm números/medidas e nenhum ficou), a busca
    seria genérica: busca cada nome.

    Args:
        variants: O produto e os links dele.

    Returns:
        Os termos de cada busca.
    """
    queries = list(dict.fromkeys(build_query(v) for v in variants))
    if len(queries) == 1:
        return queries
    word_lists = [words(v.title) for v in variants]
    shortest = min(word_lists, key=len)
    common = [w for w in dict.fromkeys(shortest) if all(w in words for words in word_lists)]
    lost_numbers = any(ch.isdigit() for w in shortest for ch in w) and not any(
        ch.isdigit() for w in common for ch in w
    )
    if len(common) < MIN_COMMON_WORDS or lost_numbers:
        return queries
    # Marca palavra por palavra: "tp link" já em comum não entra de novo.
    brand = [w for w in normalize(variants[0].brand).split() if w not in common]
    return [" ".join((brand + common)[:12])]


def removed_terms(product: Product) -> list[str]:
    """Termos que a pessoa tirou da busca na página do produto.

    Args:
        product: Produto.

    Returns:
        Os termos tirados (minúsculas, sem acento).
    """
    return (product.search_removed or "").splitlines()


def queries_for(session: Session, product: Product) -> list[str]:
    """A busca automática pelos links, sem os termos que a pessoa tirou.

    Link novo refaz a automática e os termos tirados continuam fora. Se todos saírem, vale
    a automática.

    Args:
        session: Sessão do banco.
        product: Produto.

    Returns:
        Os termos de cada busca.
    """
    removed = set(removed_terms(product))
    queries = []
    for query in search_queries(names(session, product)):
        words = [w for w in query.split() if normalize(w) not in removed]
        if words:
            queries.append(" ".join(words))
    return queries or search_queries(names(session, product))  # tudo tirado: a automática


def _save_removed(session: Session, product: Product, removed: list[str]) -> None:
    """Grava os termos tirados da busca, sem repetição e em ordem.

    Args:
        session: Sessão do banco.
        product: Produto.
        removed: Termos tirados.
    """
    product.search_removed = "\n".join(sorted(set(removed))) or None
    session.add(product)
    session.commit()


def remove_term(session: Session, product: Product, term: str) -> None:
    """Tira o termo de todas as buscas, agora e quando um link novo refizer a busca.

    O último termo não sai: a busca ficaria vazia.

    Args:
        session: Sessão do banco.
        product: Produto.
        term: Termo a tirar.
    """
    words = {normalize(w) for q in queries_for(session, product) for w in q.split()}
    term = normalize(term)
    if term in words and len(words) > 1:
        _save_removed(session, product, [*removed_terms(product), term])


def restore_term(session: Session, product: Product, term: str) -> None:
    """Devolve à busca um termo que a pessoa tinha tirado.

    Args:
        session: Sessão do banco.
        product: Produto.
        term: Termo a devolver.
    """
    _save_removed(session, product, [w for w in removed_terms(product) if w != normalize(term)])


def restore_all_terms(session: Session, product: Product) -> None:
    """Devolve à busca todos os termos tirados.

    Args:
        session: Sessão do banco.
        product: Produto.
    """
    _save_removed(session, product, [])


def _condition(value: str) -> Condition:
    """Converte o estado vindo da fonte; valor desconhecido vira "new".

    Args:
        value: Estado informado pela fonte.

    Returns:
        O estado do produto.
    """
    return Condition(value) if value in Condition.__members__ else Condition.new


def _reject(session: Session, offer: Offer | None, result: MatchResult) -> None:
    """Rejeita uma oferta salva antes que agora não bate.

    A comparação ficou mais rigorosa: a oferta sai das válidas em vez de continuar
    valendo.

    Args:
        session: Sessão do banco.
        offer: Oferta salva; None não faz nada.
        result: Resultado da comparação.
    """
    if offer is not None:
        offer.match_status = MatchStatus.rejected
        offer.match_score = result.score
        session.add(offer)


def recheck(session: Session, product: Product) -> None:
    """Revê com as regras de hoje as ofertas que a pessoa não confirmou.

    Não gasta busca: a regra ou os nomes do produto podem ter mudado depois que a oferta
    entrou. Preço de 2 a 4 unidades das outras lojas (kit sem a quantidade no nome) ou
    muito abaixo delas fica pendente.

    Args:
        session: Sessão do banco.
        product: Produto.
    """
    variants = names(session, product)
    prices = pricing.unit_prices(session, product.id)
    offers = session.exec(
        select(Offer).where(
            Offer.product_id == product.id,
            col(Offer.match_status).in_((MatchStatus.auto, MatchStatus.pending)),
        )
    ).all()
    for offer in offers:
        result = best_match(variants, _named(offer.title))
        if result.status == "rejected":
            log.info("Recusado na revisão %r: %s", offer.title, ", ".join(result.reasons))
            _reject(session, offer, result)
            continue
        status = offer.match_status
        if offer.price_source != "page":
            status, offer.match_score = MatchStatus(result.status), result.score
        elif status == MatchStatus.auto and result.status == "pending" and offer.match_score < 1:
            # A lida na página pode ter batido pelo GTIN (nota 1.0): o nome sozinho não desfaz
            # isso. Pelo nome, um nome novo do produto (link adicionado) pode mostrar que a
            # "automática" precisa de confirmação.
            status, offer.match_score = MatchStatus.pending, result.score
        if status == MatchStatus.auto and (units := pricing.likely_kit(offer, prices)):
            log.info("Pendente na revisão %r: preço de %d unidades", offer.title, units)
            status = MatchStatus.pending
        if status == MatchStatus.auto and pricing.too_cheap(offer, prices) is not None:
            log.info("Pendente na revisão %r: preço muito abaixo das outras lojas", offer.title)
            status = MatchStatus.pending
        offer.match_status = status
        session.add(offer)
    session.commit()


def discover(session: Session, product_id: int, cards: int = CARDS_WEEKLY) -> int:
    """Busca semanal: cria e atualiza as ofertas do produto.

    Semana par reabre o produto do Google de várias lojas (atualiza os preços das lojas
    que bloqueiam leitura); semana ímpar procura loja nova.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.
        cards: Quantos produtos do Google Shopping abrir (1 busca cada).

    Returns:
        Quantas ofertas novas entraram (0 se já havia busca em andamento).
    """
    product = session.get(Product, product_id)
    if product is None or not reserve(product_id):
        return 0
    try:
        new_first = utcnow().isocalendar().week % 2 == 1
        return _discover(session, product, cards, new_first)
    finally:
        _running.discard(product_id)


def _compact(text: str | None) -> str:
    """Texto normalizado só com letras e números.

    Args:
        text: Texto.

    Returns:
        O texto compacto.
    """
    return re.sub(r"[^a-z0-9]", "", normalize(text))


def _store_keys(store: Store) -> set[str]:
    """Como a loja aparece no nome mostrado pelo Google.

    "Magazine Luiza" tem "magazineluiza".

    Args:
        store: Loja.

    Returns:
        O nome compacto e o domínio sem sufixo.
    """
    return {k for k in (_compact(store.name), store.domain.split(".")[0]) if k}


def _choose(session: Session, product: Product, variants: list, limit: int, new_first: bool = True):
    """Monta a escolha dos produtos do Google Shopping a abrir para ver as lojas.

    Até `limit` na descoberta toda (cada um gasta 1 busca): os que passam na comparação
    pelo nome e a trava de pack aceita, kit ou não (a quantidade de cada loja sai do nome
    dela). Primeiro os de loja que o produto ainda não tem (sem `new_first`, não: reabre o
    de várias lojas e atualiza os preços), depois os de várias lojas, depois os mais
    parecidos. Nenhum passa: o mais parecido que a trava aceita.

    Args:
        session: Sessão do banco.
        product: Produto.
        variants: O produto e os links dele.
        limit: Máximo de produtos abertos na descoberta toda.
        new_first: Se prefere lojas que o produto ainda não tem.

    Returns:
        A função `choose(cards)` passada à busca da SerpApi.
    """
    stores = session.exec(
        select(Store)
        .join(Offer, col(Offer.store_id) == Store.id)
        .where(Offer.product_id == product.id)
    ).all()
    known = {k for s in stores for k in _store_keys(s)}
    opened: set[str] = set()

    def choose(cards: list) -> list[int]:
        """Escolhe quais produtos da lista abrir, sem repetir os já abertos.

        Args:
            cards: Produtos da lista: título, loja mostrada (`source`) e se tem várias lojas
                (`several`).

        Returns:
            As posições dos produtos a abrir.
        """
        left = limit - len(opened)
        fresh = [i for i, card in enumerate(cards) if card.title not in opened]
        if left <= 0 or not fresh:
            return []
        results = {i: best_match(variants, _named(cards[i].title)) for i in fresh}
        same = [
            i
            for i in fresh
            if results[i].status != "rejected" and pricing.allowed(product, cards[i].title)
        ]
        same.sort(
            key=lambda i: (
                new_first and not any(k in _compact(cards[i].source) for k in known),
                cards[i].several,
                results[i].score,
            ),
            reverse=True,
        )  # estável: no empate, a ordem do Google
        picks = same[:left] or [
            max(fresh, key=lambda i: (pricing.allowed(product, cards[i].title), results[i].score))
        ]
        opened.update(cards[i].title for i in picks)
        return picks

    return choose


def save_price(
    session: Session, offer: Offer, price, price_card, in_stock, source
) -> PriceSnapshot:
    """Grava o preço lido na oferta e no histórico.

    Args:
        session: Sessão do banco.
        offer: Oferta (nova ou existente).
        price: Preço à vista.
        price_card: Preço parcelado.
        in_stock: Se está disponível.
        source: De onde veio o preço ("page", "serpapi", "telegram"...).

    Returns:
        A leitura gravada.
    """
    offer.last_checked_at = utcnow()
    offer.price_source = source or "page"
    session.add(offer)
    session.flush()  # id da oferta nova
    snapshot = PriceSnapshot(
        offer_id=offer.id, price_cash=price, price_card=price_card, in_stock=in_stock
    )
    offer.last_price = snapshot.price
    session.add(snapshot)
    return snapshot


def _refresh_listed(session: Session, product: Product, variants: list, listed, started) -> None:
    """Atualiza ofertas com o preço da lista do Google, de graça.

    A lista mostra loja e preço sem abrir o produto. Vale para a oferta daquela loja que só
    tem preço pela busca e não foi atualizada agora: a de mesmo nome e mesma quantidade,
    se for uma só.

    Args:
        session: Sessão do banco.
        product: Produto.
        variants: O produto e os links dele.
        listed: Produtos da lista do Google sem link.
        started: Início desta descoberta.
    """
    offers = [
        o
        for o in session.exec(
            select(Offer).where(
                Offer.product_id == product.id,
                Offer.is_active,
                col(Offer.match_status).in_(VALID_MATCH),
            )
        ).all()
        if o.last_checked_at is None or o.last_checked_at < started
    ]
    for candidate in listed:
        if candidate.price is None or best_match(variants, candidate).status == "rejected":
            continue
        shown = _compact(candidate.seller_name)
        same = []
        for offer in offers:
            store = session.get(Store, offer.store_id)
            if not store.enabled or page_readable(store.adapter):
                continue  # lista negra; ou o monitor de 6h lê o preço na página
            if not any(k in shown for k in _store_keys(store)):
                continue
            if pack_size(offer.title) != pack_size(candidate.title):
                continue
            if match(offer, candidate).status == "rejected":
                continue  # 127V × 220V, outra cor… da mesma loja
            if fuzz.token_sort_ratio(normalize(offer.title), normalize(candidate.title)) >= 90:
                same.append(offer)
        if len(same) == 1:
            log.info("Preço da lista do Google para %r: %s", same[0].title, candidate.price)
            save_price(
                session, same[0], candidate.price, candidate.price_card, True, candidate.source
            )
            offers.remove(same[0])


def _price_links(session: Session, product: Product, started) -> None:
    """Atualiza pela busca comum do Google o preço das ofertas de lojas que o app não abre.

    Vale para oferta confirmada que a busca do Google Shopping não atualizou agora: procura a
    página dela no Google ("nome site:loja") e usa o preço que aparece no resultado. Gasta 1
    busca da SerpApi por oferta.

    Args:
        session: Sessão do banco.
        product: Produto das ofertas.
        started: Início desta busca; oferta atualizada depois disso fica como está.
    """
    offers = session.exec(
        select(Offer).where(
            Offer.product_id == product.id,
            Offer.is_active,
            Offer.match_status == MatchStatus.confirmed,
        )
    ).all()
    for offer in offers:
        if offer.last_checked_at is not None and offer.last_checked_at >= started:
            continue  # a busca já trouxe o preço agora
        store = session.get(Store, offer.store_id)
        if not store.enabled or page_readable(store.adapter):
            continue  # lista negra; ou o monitor de 6h lê o preço na página
        try:
            price = link_price(session, offer.url, offer.title or product.title)
        except Exception as exc:  # cota acabou, SerpApi fora: fica sem preço desta vez
            log.info("Preço do link %s pela busca do Google: %s", offer.url, exc)
            continue
        if price is not None:
            log.info("Preço do link pela busca do Google para %r: %s", offer.title, price)
            save_price(session, offer, price, None, True, "google")


def _discover(session: Session, product: Product, cards: int, new_first: bool = True) -> int:
    """Busca o produto nas fontes, compara e salva as ofertas.

    Lê a página das lojas que permitem (com GTIN e título completo); nas outras, usa o
    preço da busca. No fim, guarda a faixa de preço do Google e revê as ofertas.

    Args:
        session: Sessão do banco.
        product: Produto.
        cards: Quantos produtos do Google Shopping abrir.
        new_first: Se prefere lojas que o produto ainda não tem.

    Returns:
        Quantas ofertas novas entraram.
    """
    started = utcnow()
    variants = names(session, product)
    queries = queries_for(session, product)
    choose = _choose(session, product, variants, cards, new_first)
    candidates: dict[str, Candidate] = {}
    listed: list[Candidate] = []  # da lista do Google, sem link: só loja e preço
    for query in queries:
        for source, search in SOURCES.items():
            try:
                for candidate in search(session, query, choose=choose):
                    if not candidate.url:
                        listed.append(candidate)
                        continue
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
        if offer is None and not pricing.allowed(product, candidate.title):
            log.info("Fora pela trava de pack: %r", candidate.title)
            continue  # pack novo não entra; o já salvo continua sendo monitorado
        readable = store is not None and page_readable(store.adapter)  # loja nova: só a busca
        decided = offer is not None and offer.match_status == MatchStatus.confirmed
        result = None
        if not decided:
            result = best_match(variants, candidate)
            if result.status == "rejected":
                log.info("Recusado %r: %s", candidate.title, ", ".join(result.reasons))
                _reject(session, offer, result)
                continue
        # Faixa do Google só de um resultado que é o mesmo produto (pack: por unidade).
        if typical is None and candidate.typical_prices:
            low, high = candidate.typical_prices
            typical = (
                pricing.unit_price(candidate.title, low),
                pricing.unit_price(candidate.title, high),
            )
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
                    log.info("Recusado %r: %s", data.title, ", ".join(result.reasons))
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
        if price is None:
            session.add(offer)
        else:
            save_price(session, offer, price, price_card, in_stock, source)
    session.flush()
    _refresh_listed(session, product, variants, listed, started)
    _price_links(session, product, started)
    if typical is not None:
        product.typical_price_low, product.typical_price_high = typical
        session.add(product)
    session.commit()
    recheck(session, product)  # as que a busca não trouxe, e kit pelo preço com os preços novos
    log.info("Descoberta de %r: %d candidatos, %d ofertas novas", queries, len(candidates), added)
    return added


def match_reasons(variants: list, offer: Offer, prices: dict) -> list[str]:
    """Motivos da comparação para mostrar na tela de confirmação.

    Inclui o aviso de kit sem quantidade no nome ou de preço muito abaixo das outras lojas.

    Args:
        variants: O produto e os links dele.
        offer: Oferta pendente.
        prices: Preços por unidade (pricing.unit_prices).

    Returns:
        Os motivos.
    """
    reasons = best_match(variants, _named(offer.title)).reasons
    if units := pricing.likely_kit(offer, prices):
        reasons.append(f"preço de {units} unidades das outras lojas: kit sem a quantidade no nome?")
    elif (median := pricing.too_cheap(offer, prices)) is not None:
        reasons.append(f"menos da metade do preço das outras lojas ({brl(median)}): outro produto?")
    return reasons
