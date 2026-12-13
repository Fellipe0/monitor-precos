"""Telas: lista de produtos, lixeira, cadastro com preview, detalhe, ofertas e ações."""

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, col, func, select

from app import __version__, db, scheduler
from app.config import settings
from app.db import get_session
from app.mobile import tunnel
from app.models import (
    Alert,
    MatchStatus,
    Offer,
    Product,
    ProductLink,
    ProductStatus,
    SerpApiKey,
    Store,
    TelegramChannel,
)
from app.money import brl, parse_price
from app.services import (
    adding,
    discovery,
    history,
    listing,
    notifier,
    pricing,
    products,
    telegram,
    updater,
)
from app.services.products import MONITORING_PER_KEY, LimitReachedError
from app.sources import canonical_url, ensure_store, page_readable, serpapi_shopping
from app.sources.base import ProductData
from app.sources.fetcher import InvalidUrlError, validate_url
from app.sources.serpapi_shopping import InvalidKeyError
from app.sources.telegram import ChannelError

TEMPLATES = Path(__file__).parent / "templates"
log = logging.getLogger(__name__)

MESSAGES = {
    "created": "Produto salvo. Buscando o mesmo item nas outras lojas…",
    "monitoring": "Monitoramento ligado.",
    "paused": "Monitoramento pausado.",
    "purchased": "Marcado como comprado: o monitoramento deste produto terminou.",
    "trashed": "Produto movido para a lixeira. Ele é apagado de vez em 30 dias.",
    "restored": "Produto restaurado, com o monitoramento pausado.",
    "threshold": "Limiar de alerta atualizado.",
    "deleted": "Produto apagado para sempre.",
    "full": "Você já monitora o máximo de produtos. Pause um para abrir vaga ou adicione outra "
    "chave da SerpApi.",
    "no_store": "A loja deste link está na lista negra: o produto foi salvo, mas o link não é "
    "monitorado.",
    "blocked": "Loja bloqueada: ela sumiu de todos os produtos e não é mais consultada.",
    "unblocked": "Loja desbloqueada.",
    "link_added": "Link adicionado. Buscando ofertas também com o nome dele…",
    "link_removed": "Link removido.",
    "searching": "Buscando ofertas nas lojas… pode levar um minuto.",
    "already_searching": "A busca de ofertas deste produto já está rodando.",
    "packs_on": "Packs aceitos: a busca também traz ofertas em pack, pelo preço por unidade.",
    "packs_off": "A busca não traz mais pack novo. Os que já estão continuam sendo monitorados.",
    "device_removed": "Aparelho removido: ele perdeu o acesso a este PC.",
}
STATUS_LABELS = {
    ProductStatus.monitoring: "Monitorando",
    ProductStatus.paused: "Pausado",
    ProductStatus.purchased: "Comprado",
    ProductStatus.trashed: "Na lixeira",
}


def _localtime(value: datetime | None) -> str:
    """Filtro `localtime` dos templates: data e hora no fuso do PC.

    Args:
        value: Momento (em UTC).

    Returns:
        "dd/mm/aaaa hh:mm", ou "—" sem data.
    """
    return value.astimezone().strftime("%d/%m/%Y %H:%M") if value else "—"


def _count(session: Session, status: ProductStatus) -> int:
    """Quantos produtos estão na situação dada.

    Args:
        session: Sessão do banco.
        status: Situação.

    Returns:
        O número de produtos.
    """
    return session.exec(
        select(func.count()).select_from(Product).where(Product.status == status)
    ).one()


def _header(request: Request) -> dict:
    """Dados de todas as páginas: menu, cota da SerpApi, vagas, aviso e atualização.

    Args:
        request: Requisição atual (o aviso vem de ?msg=).

    Returns:
        O contexto comum dos templates.
    """
    # Página pedida por outro PC: a atualização deste PC não é assunto dele.
    remote = tunnel.REMOTE_HEADER in request.headers
    with db.new_session() as session:
        used = serpapi_shopping.usage_this_month(session)
        limit = serpapi_shopping.monthly_limit(session)
        max_monitoring = products.max_monitoring(session)
        monitoring = _count(session, ProductStatus.monitoring)
        trash = _count(session, ProductStatus.trashed)
        blocked = session.exec(
            select(func.count()).select_from(Store).where(col(Store.enabled).is_(False))
        ).one()
    return {
        "max_monitoring": max_monitoring,
        "per_key_products": products.MONITORING_PER_KEY,
        "monitoring_count": monitoring,
        "monitoring_full": monitoring >= max_monitoring,
        "trash_count": trash,
        "blocked_count": blocked,
        "serpapi_on": limit > 0,
        "serpapi_used": used,
        "serpapi_limit": limit,
        "last_check": scheduler.last_check(),
        "flash": MESSAGES.get(request.query_params.get("msg", "")),
        "status_labels": STATUS_LABELS,
        "app_version": __version__,
        "update": None if remote else updater.available(),
        "can_update": not remote and updater.can_install(updater.available()),
    }


templates = Jinja2Templates(directory=TEMPLATES, context_processors=[_header])
templates.env.filters["brl"] = brl
templates.env.filters["localtime"] = _localtime
# Muda a URL do CSS quando o arquivo muda: o WebView não usa a versão velha do cache.
templates.env.globals["css_version"] = int(
    (TEMPLATES.parent / "static" / "app.css").stat().st_mtime
)

router = APIRouter()


def _product_or_404(session: Session, product_id: int) -> Product:
    """Busca o produto ou responde 404.

    Args:
        session: Sessão do banco.
        product_id: Id do produto.

    Returns:
        O produto.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Produto não encontrado")
    return product


def _redirect(request: Request, target: str) -> Response:
    """Redireciona, inclusive quando o pedido veio de um botão HTMX.

    Args:
        request: Requisição atual.
        target: Endereço de destino.

    Returns:
        204 com HX-Redirect (HTMX) ou 303 (formulário comum).
    """
    if request.headers.get("hx-request"):  # botão HTMX: o navegador recarrega a página toda
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def _list_response(request: Request, session: Session, msg: str) -> Response:
    """A lista recarregada no lugar (botões dos cards), com o aviso da ação.

    Args:
        request: Requisição atual.
        session: Sessão do banco.
        msg: Chave do aviso em MESSAGES.

    Returns:
        O trecho da página com a lista.
    """
    context = {**listing.list_context(session), "list_flash": MESSAGES.get(msg), "list_msg": msg}
    return templates.TemplateResponse(request, "partials/product_list.html", context)


@router.get("/")
def index(request: Request, session: Session = Depends(get_session)):
    """Tela Produtos: campo para colar o link e a lista de produtos.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    return templates.TemplateResponse(request, "index.html", listing.list_context(session))


@router.get("/trash")
def trash_page(request: Request, session: Session = Depends(get_session)):
    """Tela Lixeira: produtos removidos, do mais recente para o mais antigo.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    rows = session.exec(
        select(Product)
        .where(Product.status == ProductStatus.trashed)
        .order_by(col(Product.trashed_at).desc())
    ).all()
    cards = [listing.card(session, p, stores) for p in rows]
    return templates.TemplateResponse(request, "trash.html", {"cards": cards})


@router.post("/preview")
def preview_product(
    request: Request, url: str = Form(...), session: Session = Depends(get_session)
):
    """Mostra a prévia do produto do link colado.

    Args:
        request: Requisição atual.
        url: Link colado.
        session: Sessão do banco.

    Returns:
        O trecho da página com a prévia ou a mensagem de erro.
    """
    url = url.strip()
    result, error = adding.read_link(session, url)
    if result and result.data.price_cash is None and not result.price_from_search:
        error = "Achei o produto, mas a página não mostra o preço."
    return templates.TemplateResponse(
        request, "partials/preview.html", {"result": result, "error": error, "url": url}
    )


@router.post("/products")
def create_product(
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    url: str = Form(...),
    title: str = Form(...),
    brand: str = Form(""),
    model: str = Form(""),
    gtin: str = Form(""),
    image_url: str = Form(""),
    price_cash: str = Form(""),
    price_card: str = Form(""),
    in_stock: bool = Form(True),
    condition: str = Form("new"),
    seller_name: str = Form(""),
    price_from_search: bool = Form(False),
):
    """Salva o produto confirmado na prévia e busca ofertas em segundo plano.

    Args:
        background: Tarefas que rodam depois da resposta.
        session: Sessão do banco.
        url: Link do produto.
        title: Nome do produto.
        brand: Marca.
        model: Modelo.
        gtin: Código de barras.
        image_url: Link da imagem.
        price_cash: Preço à vista, em texto.
        price_card: Preço parcelado, em texto.
        in_stock: Se está disponível.
        condition: Estado do produto.
        seller_name: Vendedor.
        price_from_search: A loja bloqueia leitura e o preço virá da busca.

    Returns:
        Redirecionamento para a página do produto (ou para a lista, sem vaga).

    Raises:
        HTTPException: 400 para link inválido ou sem nome.
    """
    try:
        validate_url(url)
    except InvalidUrlError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not title.strip():
        raise HTTPException(400, "Digite o nome do produto.")
    if _count(session, ProductStatus.monitoring) >= products.max_monitoring(session):
        return RedirectResponse("/?msg=full", status_code=303)
    data = ProductData(
        title=title, url=url, store_domain="", brand=brand, model=model, gtin=gtin,
        image_url=image_url, price_cash=parse_price(price_cash),
        price_card=parse_price(price_card), in_stock=in_stock, condition=condition,
        seller_name=seller_name,
    )  # fmt: skip
    product, store = adding.create(session, data, price_from_search)
    background.add_task(discovery.run_reserved, product.id)
    msg = "created" if store.enabled else "no_store"
    return RedirectResponse(f"/products/{product.id}?msg={msg}", status_code=303)


def _product_context(session: Session, product: Product) -> dict:
    """Tudo que a página do produto mostra.

    Args:
        session: Sessão do banco.
        product: Produto.

    Returns:
        Ofertas válidas (ativas primeiro, da mais barata), pendentes, rejeitadas,
        alertas, histórico, termos da busca e links extras.
    """
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    variants = discovery.names(session, product)
    prices = pricing.unit_prices(session, product.id)  # kit pelo preço, nas pendentes
    offers = [  # loja na lista negra não aparece
        o
        for o in session.exec(select(Offer).where(Offer.product_id == product.id)).all()
        if stores[o.store_id].enabled
    ]
    rows = []
    for offer in offers:
        if offer.match_status in (MatchStatus.rejected, MatchStatus.pending):
            continue
        price = pricing.unit_price(offer.title, offer.last_price)  # pack: por unidade
        rows.append(
            {
                "offer": offer,
                "store": stores[offer.store_id],
                "snapshot": pricing.latest_snapshot(session, offer.id),
                "price": price,
                "pack": pricing.pack_note(offer.title),
                "deviation": listing.deviation(price, product.reference_price),
                "readable": page_readable(stores[offer.store_id].adapter),
            }
        )
    # Ativas primeiro, do menor preço para o maior.
    rows.sort(key=lambda r: (not r["offer"].is_active, r["price"] or Decimal("1e12")))
    pending = [
        {
            "offer": o,
            "store": stores[o.store_id],
            "price": pricing.unit_price(o.title, o.last_price),
            "pack": pricing.pack_note(o.title),
            "reasons": discovery.match_reasons(variants, o, prices),
        }
        for o in offers
        if o.match_status == MatchStatus.pending
    ]
    rejected = sorted(
        (
            {
                "offer": o,
                "store": stores[o.store_id],
                "price": pricing.unit_price(o.title, o.last_price),
            }
            for o in offers
            if o.match_status == MatchStatus.rejected
        ),
        key=lambda r: (r["store"].name.lower(), r["offer"].title),
    )
    offer_ids = [o.id for o in offers]
    alerts = session.exec(
        select(Alert)
        .where(Alert.product_id == product.id, col(Alert.offer_id).in_(offer_ids))
        .order_by(col(Alert.sent_at).desc())
    ).all()[:10]
    offers_by_id = {o.id: o for o in offers}
    return {
        **_terms_context(session, product),
        "rows": rows,
        "pending": pending,
        "rejected": rejected,
        "alerts": alerts,
        "hist": history.build(session, product, None, "all"),
        "offers_by_id": offers_by_id,
        "stores": stores,
        "searching": discovery.is_running(product.id),
        "best": next((r for r in rows if r["offer"].is_active and r["price"]), None),
        "days_left": products.days_left(product),
        "links": variants[1:],
    }


def _terms_context(session: Session, product: Product) -> dict:
    """Termos da busca do produto e os termos que a pessoa tirou.

    Args:
        session: Sessão do banco.
        product: Produto.

    Returns:
        O produto, uma lista de palavras por busca (cada palavra uma vez) e os tirados.
    """
    queries = discovery.queries_for(session, product)
    return {
        "product": product,
        "queries": [list(dict.fromkeys(q.split())) for q in queries],
        "removed": discovery.removed_terms(product),
    }


def _edit_terms(request: Request, session: Session, product_id: int, change) -> Response:
    """Aplica a mudança nos termos e devolve o bloco de termos atualizado.

    Args:
        request: Requisição atual.
        session: Sessão do banco.
        product_id: Id do produto.
        change: Função que recebe o produto e muda os termos.

    Returns:
        O trecho da página com os termos.

    Raises:
        HTTPException: 404 se o produto não existe; 400 se está na lixeira.
    """
    product = _product_or_404(session, product_id)
    if product.status == ProductStatus.trashed:
        raise HTTPException(400, "Produto na lixeira não é editado.")
    change(product)
    return templates.TemplateResponse(
        request, "partials/search_terms.html", _terms_context(session, product)
    )


@router.post("/products/{product_id}/terms/remove")
def remove_search_term(
    request: Request,
    product_id: int,
    term: str = Form(...),
    session: Session = Depends(get_session),
):
    """Tira um termo da busca do produto.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        term: Termo a tirar.
        session: Sessão do banco.

    Returns:
        O trecho da página com os termos.
    """
    return _edit_terms(
        request, session, product_id, lambda p: discovery.remove_term(session, p, term)
    )


@router.post("/products/{product_id}/terms/restore")
def restore_search_term(
    request: Request,
    product_id: int,
    term: str = Form(...),
    session: Session = Depends(get_session),
):
    """Devolve à busca um termo tirado.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        term: Termo a devolver.
        session: Sessão do banco.

    Returns:
        O trecho da página com os termos.
    """
    return _edit_terms(
        request, session, product_id, lambda p: discovery.restore_term(session, p, term)
    )


@router.post("/products/{product_id}/terms/reset")
def reset_search_terms(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Devolve à busca todos os termos tirados.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        session: Sessão do banco.

    Returns:
        O trecho da página com os termos.
    """
    return _edit_terms(
        request, session, product_id, lambda p: discovery.restore_all_terms(session, p)
    )


@router.get("/products/{product_id}")
def product_page(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Página do produto.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        session: Sessão do banco.

    Returns:
        A página renderizada.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = _product_or_404(session, product_id)
    return templates.TemplateResponse(request, "product.html", _product_context(session, product))


@router.get("/products/{product_id}/history")
def product_history(
    request: Request,
    product_id: int,
    store: str = "",
    period: str = "all",
    session: Session = Depends(get_session),
):
    """Seção de histórico filtrada.

    O período vale para o gráfico e as tabelas; a loja, só para a tabela por site.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        store: Id da loja escolhida, em texto ("" para todas).
        period: Período ("7", "30" ou "all").
        session: Sessão do banco.

    Returns:
        O trecho da página com o histórico.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = _product_or_404(session, product_id)
    store_id = int(store) if store.isdigit() else None
    context = {"product": product, "hist": history.build(session, product, store_id, period)}
    return templates.TemplateResponse(request, "partials/history.html", context)


@router.get("/products/{product_id}/offers")
def product_offers(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Lista de ofertas do produto, recarregada no lugar.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        session: Sessão do banco.

    Returns:
        O trecho da página com as ofertas.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = _product_or_404(session, product_id)
    return templates.TemplateResponse(
        request, "partials/offers.html", _product_context(session, product)
    )


@router.post("/offers/{offer_id}/match")
def decide_offer(
    request: Request,
    offer_id: int,
    decision: MatchStatus = Form(...),
    session: Session = Depends(get_session),
):
    """Resposta da pessoa a "Confirme se esse produto coincide".

    Args:
        request: Requisição atual.
        offer_id: Id da oferta.
        decision: "confirmed" (é o mesmo) ou "rejected" (não é).
        session: Sessão do banco.

    Returns:
        O trecho da página com as ofertas, com o valor médio recalculado.

    Raises:
        HTTPException: 404 se a oferta não existe; 400 para outra decisão.
    """
    offer = session.get(Offer, offer_id)
    if offer is None:
        raise HTTPException(404, "Oferta não encontrada")
    if decision not in (MatchStatus.confirmed, MatchStatus.rejected):
        raise HTTPException(400, "Decisão inválida")
    offer.match_status = decision
    session.add(offer)
    session.commit()
    pricing.update_reference(session, offer.product_id)
    product = _product_or_404(session, offer.product_id)
    return templates.TemplateResponse(
        request, "partials/offers.html", _product_context(session, product)
    )


@router.post("/products/{product_id}/links")
def add_link(
    request: Request,
    product_id: int,
    background: BackgroundTasks,
    url: str = Form(...),
    session: Session = Depends(get_session),
):
    """Adiciona outro link do mesmo produto.

    O nome dele vira mais uma busca e mais um nome para comparar as ofertas. Se for de
    loja liberada, entra também como oferta confirmada.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        background: Tarefas que rodam depois da resposta.
        url: Link a adicionar.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a página do produto, ou o erro se o link não pôde ser lido
        ou já está no produto.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = _product_or_404(session, product_id)
    result, error = adding.read_link(session, url.strip())
    if result is None:
        return templates.TemplateResponse(request, "partials/error.html", {"message": error})
    data = result.data
    title = data.title or product.title  # link sem nome: é o mesmo produto
    link_url = canonical_url(data.url or url.strip())
    known = {
        canonical_url(product.source_url),
        *(link.url for link in discovery.names(session, product)[1:]),
    }
    if link_url in known:
        message = "Esse link já está neste produto."
        return templates.TemplateResponse(request, "partials/error.html", {"message": message})
    session.add(
        ProductLink(
            product_id=product.id,
            url=link_url,
            title=title[:500],
            brand=data.brand or product.brand,  # a marca é a mesma; o site pode não informar
            model=data.model,
            gtin=data.gtin,
        )
    )
    offers = session.exec(select(Offer.url).where(Offer.product_id == product.id)).all()
    adapter = "google_shopping" if result.price_from_search else "generic_jsonld"
    store = result.store or ensure_store(session, link_url, adapter=adapter)
    adding.page_opened(session, store, result.price_from_search)
    if store.enabled and link_url not in {canonical_url(u) for u in offers}:
        adding.add_confirmed_offer(
            session, product, store, link_url, title, data.price_cash,
            data.price_card, data.in_stock, data.condition, data.seller_name,
        )  # fmt: skip
    session.commit()
    if discovery.reserve(product.id):
        background.add_task(discovery.run_reserved, product.id)
    return _redirect(request, f"/products/{product_id}?msg=link_added")


@router.post("/products/{product_id}/links/{link_id}/delete")
def remove_link(
    request: Request, product_id: int, link_id: int, session: Session = Depends(get_session)
):
    """Remove um link extra do produto.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        link_id: Id do link.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a página do produto.

    Raises:
        HTTPException: 404 se o link não existe ou é de outro produto.
    """
    link = session.get(ProductLink, link_id)
    if link is None or link.product_id != product_id:
        raise HTTPException(404, "Link não encontrado")
    session.delete(link)
    session.commit()
    return _redirect(request, f"/products/{product_id}?msg=link_removed")


@router.post("/products/{product_id}/discover")
def discover_now(
    request: Request,
    product_id: int,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
):
    """Busca as ofertas agora, sem esperar a busca semanal (gasta buscas da SerpApi).

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        background: Tarefas que rodam depois da resposta.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a página do produto, avisando se já havia busca rodando.

    Raises:
        HTTPException: 404 se o produto não existe; 400 se está na lixeira.
    """
    product = _product_or_404(session, product_id)
    if product.status == ProductStatus.trashed:
        raise HTTPException(400, "Produto na lixeira não é buscado.")
    msg = "already_searching"
    if discovery.reserve(product.id):  # já marca "buscando" antes de a página recarregar
        background.add_task(discovery.run_reserved, product.id)
        msg = "searching"
    return _redirect(request, f"/products/{product_id}?msg={msg}")


def _recompute_with_store(session: Session, store_id: int) -> None:
    """Recalcula o valor médio dos produtos que têm oferta nesta loja.

    A loja entrou ou saiu da conta.

    Args:
        session: Sessão do banco.
        store_id: Id da loja.
    """
    ids = session.exec(select(Offer.product_id).where(Offer.store_id == store_id).distinct())
    for product_id in ids.all():
        pricing.update_reference(session, product_id)


@router.post("/stores/{store_id}/block")
def block_store(
    request: Request,
    store_id: int,
    back: str = Form(""),
    session: Session = Depends(get_session),
):
    """Bloqueia a loja: some de todos os produtos, não é consultada e sai do valor médio.

    Args:
        request: Requisição atual.
        store_id: Id da loja.
        back: Página do produto para voltar; senão, volta para Lojas.
        session: Sessão do banco.

    Returns:
        Redirecionamento com o aviso.

    Raises:
        HTTPException: 404 se a loja não existe.
    """
    store = session.get(Store, store_id)
    if store is None:
        raise HTTPException(404, "Loja não encontrada")
    store.enabled = False
    session.add(store)
    session.commit()
    _recompute_with_store(session, store_id)
    target = back if back.startswith("/products/") else "/stores"
    return _redirect(request, f"{target}?msg=blocked")


@router.post("/stores/{store_id}/unblock")
def unblock_store(request: Request, store_id: int, session: Session = Depends(get_session)):
    """Libera a loja de novo.

    Args:
        request: Requisição atual.
        store_id: Id da loja.
        session: Sessão do banco.

    Returns:
        Redirecionamento para Lojas com o aviso.

    Raises:
        HTTPException: 404 se a loja não existe.
    """
    store = session.get(Store, store_id)
    if store is None:
        raise HTTPException(404, "Loja não encontrada")
    store.enabled = True
    session.add(store)
    session.commit()
    _recompute_with_store(session, store_id)
    return _redirect(request, "/stores?msg=unblocked")


@router.get("/stores")
def stores_page(request: Request, session: Session = Depends(get_session)):
    """Tela Lojas: liberadas e bloqueadas.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    stores = session.exec(select(Store).order_by(Store.name)).all()
    return templates.TemplateResponse(
        request,
        "stores.html",
        {
            "allowed": [s for s in stores if s.enabled],
            "blocked": [s for s in stores if not s.enabled],
        },
    )


def _telegram_context(session: Session, notice: str = "", error: str = "", typed: str = "") -> dict:
    """Dados da tela Telegram: os canais e o resultado da última ação.

    Args:
        session: Sessão do banco.
        notice: Aviso de sucesso.
        error: Motivo da recusa.
        typed: O que a pessoa digitou, para não perder quando dá erro.

    Returns:
        O contexto do template.
    """
    channels = session.exec(select(TelegramChannel).order_by(TelegramChannel.title)).all()
    return {
        "channels": channels,
        "every": settings.telegram_check_minutes,
        "notice": notice,
        "error": error,
        "typed": typed,
    }


@router.get("/telegram")
def telegram_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """Tela Telegram: canais onde o app procura promoções.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    return templates.TemplateResponse(request, "telegram.html", _telegram_context(session))


@router.post("/telegram/channels")
def add_telegram_channel(
    request: Request, channel: str = Form(""), session: Session = Depends(get_session)
) -> Response:
    """Cadastra um canal, conferindo no Telegram que ele tem prévia pública.

    Args:
        request: Requisição atual.
        channel: Nome, @nome ou link do canal.
        session: Sessão do banco.

    Returns:
        O painel dos canais, com o aviso ou o motivo da recusa.
    """
    try:
        added = telegram.add_channel(session, channel)
    except ChannelError as exc:
        context = _telegram_context(session, error=str(exc), typed=channel)
    else:
        notice = (
            f"Canal @{added.name} adicionado. As promoções que chegarem nele são lidas a cada "
            f"{settings.telegram_check_minutes} minutos."
        )
        context = _telegram_context(session, notice=notice)
    return templates.TemplateResponse(request, "partials/telegram_panel.html", context)


@router.post("/telegram/channels/{channel_id}/delete")
def delete_telegram_channel(
    request: Request, channel_id: int, session: Session = Depends(get_session)
) -> Response:
    """Tira o canal da lista; as ofertas que ele trouxe continuam.

    Args:
        request: Requisição atual.
        channel_id: Id do canal.
        session: Sessão do banco.

    Returns:
        O painel dos canais.
    """
    telegram.remove_channel(session, channel_id)
    context = _telegram_context(session, notice="Canal removido.")
    return templates.TemplateResponse(request, "partials/telegram_panel.html", context)


def _keys_panel(
    request: Request, session: Session, notice: str = "", error: str = "", error_for: str = ""
) -> Response:
    """Conteúdo da modal de chaves da SerpApi.

    Erro volta com 200 para o HTMX trocar o conteúdo.

    Args:
        request: Requisição atual.
        session: Sessão do banco.
        notice: Aviso de sucesso.
        error: Mensagem de erro.
        error_for: Campo do erro ("new" ou o id da chave).

    Returns:
        O trecho da página com as chaves.
    """
    return templates.TemplateResponse(
        request,
        "partials/serpapi_keys.html",
        {
            "keys": serpapi_shopping.key_status(session),
            "per_key_limit": settings.serpapi_monthly_limit,
            "per_key_products": MONITORING_PER_KEY,
            "notice": notice,
            "error": error,
            "error_for": error_for,
        },
    )


def _keys_changed(response: Response) -> Response:
    """Avisa a página que as chaves mudaram (ela recarrega ao fechar a modal).

    Menu, cota e vagas mudam com as chaves.

    Args:
        response: Resposta a marcar.

    Returns:
        A mesma resposta, com o cabeçalho HX-Trigger.
    """
    # A página recarrega ao fechar a modal: menu, cota e vagas mudam com as chaves.
    response.headers["HX-Trigger"] = "serpapi-keys-changed"
    return response


def _key_or_404(session: Session, key_id: int) -> SerpApiKey:
    """Busca a chave da SerpApi ou responde 404.

    Args:
        session: Sessão do banco.
        key_id: Id da chave.

    Returns:
        A chave.

    Raises:
        HTTPException: 404 se a chave não existe.
    """
    key = session.get(SerpApiKey, key_id)
    if key is None:
        raise HTTPException(404, "Chave não encontrada")
    return key


def _saved(checked: bool, what: str) -> str:
    """Aviso de chave salva, dizendo se ela já foi conferida na SerpApi.

    Args:
        checked: Se a SerpApi respondeu.
        what: Início do aviso ("Chave adicionada.").

    Returns:
        O aviso completo.
    """
    if checked:
        return f"{what} Ela já foi conferida na SerpApi."
    return f"{what} Não deu para conferir na SerpApi agora; o app confere na próxima busca."


@router.get("/serpapi/keys")
def serpapi_keys(request: Request, session: Session = Depends(get_session)):
    """Abre a modal de chaves da SerpApi.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O trecho da página com as chaves.
    """
    return _keys_panel(request, session)


@router.post("/serpapi/keys")
def add_serpapi_key(request: Request, key: str = Form(""), session: Session = Depends(get_session)):
    """Adiciona uma chave da SerpApi no fim da fila.

    Args:
        request: Requisição atual.
        key: Chave colada.
        session: Sessão do banco.

    Returns:
        A modal de chaves, com o aviso ou o erro.
    """
    try:
        checked = serpapi_shopping.add_key(session, key)
    except InvalidKeyError as exc:
        return _keys_panel(request, session, error=str(exc), error_for="new")
    return _keys_changed(_keys_panel(request, session, notice=_saved(checked, "Chave adicionada.")))


@router.post("/serpapi/required")
def add_required_serpapi_key(
    request: Request, key: str = Form(""), session: Session = Depends(get_session)
):
    """Primeira chave, pela modal obrigatória.

    Deu certo: a página inteira recarrega sem a modal.

    Args:
        request: Requisição atual.
        key: Chave colada.
        session: Sessão do banco.

    Returns:
        HX-Refresh para recarregar a página, ou a modal com o erro.
    """
    try:
        serpapi_shopping.add_key(session, key)
    except InvalidKeyError as exc:
        return templates.TemplateResponse(
            request, "partials/serpapi_required.html", {"error": str(exc)}
        )
    return Response(headers={"HX-Refresh": "true"})


@router.post("/serpapi/keys/{key_id}")
def replace_serpapi_key(
    request: Request, key_id: int, key: str = Form(""), session: Session = Depends(get_session)
):
    """Troca uma chave da SerpApi, mantendo o lugar na fila.

    Args:
        request: Requisição atual.
        key_id: Id da chave.
        key: Chave nova.
        session: Sessão do banco.

    Returns:
        A modal de chaves, com o aviso ou o erro.

    Raises:
        HTTPException: 404 se a chave não existe.
    """
    current = _key_or_404(session, key_id)
    try:
        checked = serpapi_shopping.replace_key(session, current, key)
    except InvalidKeyError as exc:
        return _keys_panel(request, session, error=str(exc), error_for=str(key_id))
    return _keys_changed(_keys_panel(request, session, notice=_saved(checked, "Chave trocada.")))


@router.post("/serpapi/keys/{key_id}/delete")
def remove_serpapi_key(request: Request, key_id: int, session: Session = Depends(get_session)):
    """Remove uma chave da SerpApi.

    Args:
        request: Requisição atual.
        key_id: Id da chave.
        session: Sessão do banco.

    Returns:
        A modal de chaves, com o aviso.

    Raises:
        HTTPException: 404 se a chave não existe.
    """
    serpapi_shopping.remove_key(session, _key_or_404(session, key_id))
    return _keys_changed(_keys_panel(request, session, notice="Chave removida."))


@router.post("/products/{product_id}/threshold")
def set_threshold(product_id: int, pct: str = Form(...), session: Session = Depends(get_session)):
    """Muda quanto abaixo do valor médio (%) o preço precisa ficar para alertar.

    Args:
        product_id: Id do produto.
        pct: Percentual digitado (aceita vírgula).
        session: Sessão do banco.

    Returns:
        Redirecionamento para a página do produto.

    Raises:
        HTTPException: 404 se o produto não existe; 400 se não é número entre 0 e 90.
    """
    product = _product_or_404(session, product_id)
    try:
        value = Decimal(pct.replace(",", "."))
    except InvalidOperation as exc:
        raise HTTPException(400, "Informe um número, ex.: 5") from exc
    if not Decimal("0") < value < Decimal("90"):
        raise HTTPException(400, "O limiar precisa ficar entre 0 e 90%.")
    product.alert_threshold_pct = value
    session.add(product)
    session.commit()
    return RedirectResponse(f"/products/{product_id}?msg=threshold", status_code=303)


@router.post("/products/{product_id}/packs")
def set_allow_packs(
    request: Request,
    product_id: int,
    allow: bool = Form(...),
    session: Session = Depends(get_session),
):
    """Caixa "Aceitar packs": a busca também traz pack ou só anúncio de 1 unidade.

    Não mexe nas ofertas já salvas.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        allow: Se aceita packs.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a página do produto.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    product = _product_or_404(session, product_id)
    product.allow_packs = allow
    session.add(product)
    session.commit()
    pricing.update_reference(session, product.id)
    return _redirect(request, f"/products/{product_id}?msg={'packs_on' if allow else 'packs_off'}")


@router.post("/products/{product_id}/status")
def set_status(
    request: Request,
    product_id: int,
    status: ProductStatus = Form(...),
    back: str = Form(""),
    session: Session = Depends(get_session),
):
    """Monitora, pausa ou marca como comprado.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        status: Situação nova.
        back: "list" devolve a lista (switch do card); senão, a página do produto.
        session: Sessão do banco.

    Returns:
        A lista recarregada ou o redirecionamento, com o aviso (ou "sem vaga").

    Raises:
        HTTPException: 404 se o produto não existe; 400 para "trashed".
    """
    product = _product_or_404(session, product_id)
    if status == ProductStatus.trashed:
        raise HTTPException(400, "Para a lixeira, use o botão da lixeira.")
    try:
        products.set_status(session, product, status)
        msg = status.value
    except LimitReachedError:
        msg = "full"
    if back == "list":
        return _list_response(request, session, msg)
    return _redirect(request, f"/products/{product_id}?msg={msg}")


@router.post("/products/{product_id}/trash")
def move_to_trash(
    request: Request,
    product_id: int,
    back: str = Form(""),
    session: Session = Depends(get_session),
):
    """Tira do monitoramento; apagado de vez em 30 dias, se não for restaurado.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        back: "list" devolve a lista; senão, redireciona para Produtos.
        session: Sessão do banco.

    Returns:
        A lista recarregada ou o redirecionamento, com o aviso.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    products.trash(session, _product_or_404(session, product_id))
    if back == "list":
        return _list_response(request, session, "trashed")
    return _redirect(request, "/?msg=trashed")


@router.post("/products/{product_id}/restore")
def restore(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Tira o produto da lixeira, com o monitoramento pausado.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a Lixeira com o aviso.

    Raises:
        HTTPException: 404 se o produto não existe.
    """
    products.set_status(session, _product_or_404(session, product_id), ProductStatus.paused)
    return _redirect(request, "/trash?msg=restored")


@router.post("/products/{product_id}/delete")
def delete_product(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Apaga agora o produto da lixeira, com ofertas, histórico e alertas. Não tem volta.

    Args:
        request: Requisição atual.
        product_id: Id do produto.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a Lixeira com o aviso.

    Raises:
        HTTPException: 404 se não existe; 400 se não está na lixeira; 409 se a busca de
            ofertas dele ainda está rodando.
    """
    product = _product_or_404(session, product_id)
    if product.status != ProductStatus.trashed:
        raise HTTPException(400, "Mova o produto para a lixeira antes de apagar.")
    if discovery.is_running(product_id):
        raise HTTPException(409, "A busca de ofertas deste produto ainda está rodando.")
    products.purge(session, product_id)
    return _redirect(request, "/trash?msg=deleted")


@router.get("/update")
def update_notice(request: Request):
    """Aviso de versão nova para a página aberta.

    Args:
        request: Requisição atual.

    Returns:
        204 (nada muda) enquanto não houver versão nova; senão, o aviso.
    """
    release = updater.available()
    if release is None:
        return Response(status_code=204)
    return templates.TemplateResponse(request, "partials/update.html")


@router.post("/update")
def update(request: Request):
    """Botão "Atualizar agora": baixa o instalador e fecha o app, que volta atualizado.

    Args:
        request: Requisição atual.

    Returns:
        O aviso com o andamento ou o erro do download.

    Raises:
        HTTPException: 409 se não há atualização que o app possa instalar.
    """
    release = updater.available()
    if not updater.can_install(release):
        raise HTTPException(409, "Não há atualização para instalar por aqui.")
    try:
        updater.install(release)
        message = "Atualização baixada. O app fecha, instala a versão nova e abre de novo sozinho."
    except updater.UpdateError as exc:
        message = str(exc)
    return templates.TemplateResponse(
        request, "partials/update.html", {"update": release, "update_message": message}
    )


@router.post("/debug/test-notification")
def test_notification():
    """Mostra uma notificação de teste (só com DEBUG=true).

    Returns:
        {"sent": True}.

    Raises:
        HTTPException: 404 com DEBUG desligado.
    """
    if not settings.debug:
        raise HTTPException(404, "Ative DEBUG=true no .env para usar esta rota")
    notifier.notify(
        "Produto de teste",
        "Loja Teste",
        Decimal("1299.90"),
        Decimal("1499.90"),
        Decimal("13.3"),
        "https://www.example.com/",
    )
    return {"sent": True}
