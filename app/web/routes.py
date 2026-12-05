"""Telas: lista de produtos, lixeira, cadastro com preview, detalhe, ofertas e ações."""

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, col, func, select

from app import __version__, db, scheduler
from app.config import settings
from app.db import get_session
from app.models import (
    VALID_MATCH,
    Alert,
    Condition,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductLink,
    ProductStatus,
    SerpApiKey,
    Store,
    utcnow,
)
from app.money import brl, parse_price
from app.services import discovery, history, notifier, pricing, products, updater
from app.services.preview import PreviewResult, preview
from app.services.products import MONITORING_PER_KEY, LimitReachedError
from app.sources import canonical_url, ensure_store, serpapi_shopping
from app.sources.base import PageReadingBlocked, ParseError
from app.sources.fetcher import BlockedError, FetchError, InvalidUrlError, validate_url
from app.sources.serpapi_shopping import InvalidKeyError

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
}
STATUS_LABELS = {
    ProductStatus.monitoring: "Monitorando",
    ProductStatus.paused: "Pausado",
    ProductStatus.purchased: "Comprado",
    ProductStatus.trashed: "Na lixeira",
}


def _localtime(value: datetime | None) -> str:
    return value.astimezone().strftime("%d/%m/%Y %H:%M") if value else "—"


def _count(session: Session, status: ProductStatus) -> int:
    return session.exec(
        select(func.count()).select_from(Product).where(Product.status == status)
    ).one()


def _header(request: Request) -> dict:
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
        "update": updater.available(),
        "can_update": updater.can_install(updater.available()),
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
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Produto não encontrado")
    return product


def _redirect(request: Request, target: str) -> Response:
    if request.headers.get("hx-request"):  # botão HTMX: o navegador recarrega a página toda
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def _deviation(price: Decimal | None, reference: Decimal | None) -> Decimal | None:
    """% acima (+) ou abaixo (−) do valor médio."""
    if price is None or not reference:
        return None
    return ((price / reference - 1) * 100).quantize(Decimal("0.1"))


def _card(session: Session, product: Product, stores: dict[int, Store]) -> dict:
    offers = session.exec(
        select(Offer)
        .join(Store, col(Store.id) == Offer.store_id)
        .where(
            Offer.product_id == product.id,
            Offer.is_active,
            col(Offer.match_status).in_(VALID_MATCH),
            col(Offer.last_price).is_not(None),
            Store.enabled,
        )
    ).all()
    prices = {o.id: pricing.unit_price(o.title, o.last_price) for o in offers}
    best = min(offers, key=lambda o: prices[o.id], default=None)
    pending = session.exec(  # as mesmas da caixa "Confirme" da tela do produto
        select(func.count())
        .select_from(Offer)
        .join(Store, col(Store.id) == Offer.store_id)
        .where(
            Offer.product_id == product.id,
            Offer.match_status == MatchStatus.pending,
            Store.enabled,
        )
    ).one()
    return {
        "product": product,
        "best": best,
        "best_price": prices[best.id] if best else None,
        "best_store": stores[best.store_id].name if best else None,
        "deviation": _deviation(prices[best.id] if best else None, product.reference_price),
        "stores": len({o.store_id for o in offers}),
        "last_checked": max((o.last_checked_at for o in offers if o.last_checked_at), default=None),
        "searching": discovery.is_running(product.id),
        "days_left": products.days_left(product),
        "pending": pending,
    }


def _list_context(session: Session) -> dict:
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    rows = session.exec(
        select(Product)
        .where(Product.status != ProductStatus.trashed)
        .order_by(col(Product.id).desc())
    ).all()
    cards = [_card(session, p, stores) for p in rows]
    # Dentro de cada grupo, o maior desconto sobre o valor médio primeiro.
    cards.sort(key=lambda c: c["deviation"] if c["deviation"] is not None else Decimal("1e9"))
    monitoring = [c for c in cards if c["product"].status == ProductStatus.monitoring]
    others = [c for c in cards if c["product"].status != ProductStatus.monitoring]
    return {"active": monitoring, "inactive": others}


def _list_response(request: Request, session: Session, msg: str) -> Response:
    """A lista recarregada no lugar (botões dos cards), com o aviso da ação."""
    context = {**_list_context(session), "list_flash": MESSAGES.get(msg), "list_msg": msg}
    return templates.TemplateResponse(request, "partials/product_list.html", context)


@router.get("/")
def index(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "index.html", _list_context(session))


@router.get("/trash")
def trash_page(request: Request, session: Session = Depends(get_session)):
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    rows = session.exec(
        select(Product)
        .where(Product.status == ProductStatus.trashed)
        .order_by(col(Product.trashed_at).desc())
    ).all()
    cards = [_card(session, p, stores) for p in rows]
    return templates.TemplateResponse(request, "trash.html", {"cards": cards})


def _read_link(session: Session, url: str) -> tuple[PreviewResult | None, str | None]:
    """Lê a página do link colado. Devolve (resultado, None) ou (None, mensagem de erro)."""
    try:
        return preview(session, url), None
    except InvalidUrlError as exc:
        return None, f"Link inválido: {exc}"
    except BlockedError:
        return None, "A loja bloqueou a leitura desta página. Tente de novo em alguns minutos."
    except (FetchError, httpx.HTTPError) as exc:
        return None, f"Não deu para abrir a página: {exc}"
    except (ParseError, PageReadingBlocked) as exc:
        return None, str(exc)
    except Exception as exc:  # link fora do esperado: mensagem na tela, não erro 500
        log.exception("Falha ao ler o link %s", url)
        return None, f"Não deu para ler este link: {exc}"


def _add_confirmed_offer(
    session: Session,
    product: Product,
    store: Store,
    url: str,
    title: str,
    price_cash: Decimal | None,
    price_card: Decimal | None = None,
    in_stock: bool = True,
    condition: str = "new",
    seller_name: str | None = None,
) -> None:
    """Oferta do link que o próprio usuário colou: é o mesmo produto, sem comparar."""
    snapshot = (
        PriceSnapshot(price_cash=price_cash, price_card=price_card, in_stock=in_stock)
        if price_cash
        else None
    )
    offer = Offer(
        product_id=product.id,
        store_id=store.id,
        url=url,
        title=title[:500],
        seller_name=seller_name or None,
        condition=condition if condition in Condition.__members__ else Condition.new,
        match_status=MatchStatus.confirmed,
        match_score=1.0,
        last_price=snapshot.price if snapshot else None,
        last_checked_at=utcnow() if snapshot else None,
    )
    session.add(offer)
    session.flush()
    if snapshot:
        snapshot.offer_id = offer.id
        session.add(snapshot)


@router.post("/preview")
def preview_product(
    request: Request, url: str = Form(...), session: Session = Depends(get_session)
):
    url = url.strip()
    result, error = _read_link(session, url)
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
    try:
        validate_url(url)
    except InvalidUrlError as exc:
        raise HTTPException(400, str(exc)) from exc
    if _count(session, ProductStatus.monitoring) >= products.max_monitoring(session):
        return RedirectResponse("/?msg=full", status_code=303)
    url = canonical_url(url)  # sem rastreio: a descoberta não duplica a oferta de origem
    product = Product(
        title=title.strip()[:500],
        brand=brand.strip() or None,
        model=model.strip() or None,
        gtin=gtin.strip() or None,
        image_url=image_url.strip() or None,
        source_url=url,
    )
    session.add(product)
    session.flush()
    # Site que bloqueia leitura: preço pela busca do Google; senão a página é lida.
    adapter = "google_shopping" if price_from_search else "generic_jsonld"
    store = ensure_store(session, url, adapter=adapter)
    if store.enabled:
        _add_confirmed_offer(
            session, product, store, url, product.title, parse_price(price_cash),
            parse_price(price_card), in_stock, condition, seller_name.strip(),
        )  # fmt: skip
    session.commit()
    discovery.reserve(product.id)
    background.add_task(discovery.run_reserved, product.id)
    msg = "created" if store.enabled else "no_store"
    return RedirectResponse(f"/products/{product.id}?msg={msg}", status_code=303)


def _product_context(session: Session, product: Product) -> dict:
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
                "deviation": _deviation(price, product.reference_price),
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
    """Termos da busca do produto, uma lista de palavras por busca, cada palavra uma vez, e os
    termos que a pessoa tirou."""
    queries = discovery.queries_for(session, product)
    return {
        "product": product,
        "queries": [list(dict.fromkeys(q.split())) for q in queries],
        "removed": discovery.removed_terms(product),
    }


def _edit_terms(request: Request, session: Session, product_id: int, change) -> Response:
    """Aplica a mudança nos termos e devolve o bloco de termos atualizado."""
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
    return _edit_terms(
        request, session, product_id, lambda p: discovery.restore_term(session, p, term)
    )


@router.post("/products/{product_id}/terms/reset")
def reset_search_terms(request: Request, product_id: int, session: Session = Depends(get_session)):
    return _edit_terms(
        request, session, product_id, lambda p: discovery.restore_all_terms(session, p)
    )


@router.get("/products/{product_id}")
def product_page(request: Request, product_id: int, session: Session = Depends(get_session)):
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
    """Seção de histórico filtrada (período no gráfico e nas tabelas; loja na tabela por site)."""
    product = _product_or_404(session, product_id)
    store_id = int(store) if store.isdigit() else None
    context = {"product": product, "hist": history.build(session, product, store_id, period)}
    return templates.TemplateResponse(request, "partials/history.html", context)


@router.get("/products/{product_id}/offers")
def product_offers(request: Request, product_id: int, session: Session = Depends(get_session)):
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
    """Outro link do mesmo produto: o nome dele vira mais uma busca e mais um nome para
    comparar as ofertas. Se for de loja aprovada, entra também como oferta confirmada."""
    product = _product_or_404(session, product_id)
    result, error = _read_link(session, url.strip())
    if result is None:
        return templates.TemplateResponse(request, "partials/error.html", {"message": error})
    data = result.data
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
            title=data.title[:500],
            brand=data.brand or product.brand,  # a marca é a mesma; o site pode não informar
            model=data.model,
            gtin=data.gtin,
        )
    )
    offers = session.exec(select(Offer.url).where(Offer.product_id == product.id)).all()
    adapter = "google_shopping" if result.price_from_search else "generic_jsonld"
    store = result.store or ensure_store(session, link_url, adapter=adapter)
    if store.enabled and link_url not in {canonical_url(u) for u in offers}:
        _add_confirmed_offer(
            session, product, store, link_url, data.title, data.price_cash,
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
    """Busca as ofertas agora, sem esperar a busca semanal (gasta buscas da SerpApi)."""
    product = _product_or_404(session, product_id)
    if product.status == ProductStatus.trashed:
        raise HTTPException(400, "Produto na lixeira não é buscado.")
    msg = "already_searching"
    if discovery.reserve(product.id):  # já marca "buscando" antes de a página recarregar
        background.add_task(discovery.run_reserved, product.id)
        msg = "searching"
    return _redirect(request, f"/products/{product_id}?msg={msg}")


def _recompute_with_store(session: Session, store_id: int) -> None:
    """Valor médio dos produtos que têm oferta nesta loja (ela entrou ou saiu da conta)."""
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
    """Lista negra: a loja some de todos os produtos, não é consultada e sai do valor médio."""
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
    stores = session.exec(select(Store).order_by(Store.name)).all()
    return templates.TemplateResponse(
        request,
        "stores.html",
        {
            "allowed": [s for s in stores if s.enabled],
            "blocked": [s for s in stores if not s.enabled],
        },
    )


def _keys_panel(
    request: Request, session: Session, notice: str = "", error: str = "", error_for: str = ""
) -> Response:
    """Conteúdo da modal de chaves. Erro volta com 200 para o HTMX trocar o conteúdo."""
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
    # A página recarrega ao fechar a modal: menu, cota e vagas mudam com as chaves.
    response.headers["HX-Trigger"] = "serpapi-keys-changed"
    return response


def _key_or_404(session: Session, key_id: int) -> SerpApiKey:
    key = session.get(SerpApiKey, key_id)
    if key is None:
        raise HTTPException(404, "Chave não encontrada")
    return key


def _saved(checked: bool, what: str) -> str:
    if checked:
        return f"{what} Ela já foi conferida na SerpApi."
    return f"{what} Não deu para conferir na SerpApi agora; o app confere na próxima busca."


@router.get("/serpapi/keys")
def serpapi_keys(request: Request, session: Session = Depends(get_session)):
    return _keys_panel(request, session)


@router.post("/serpapi/keys")
def add_serpapi_key(request: Request, key: str = Form(""), session: Session = Depends(get_session)):
    try:
        checked = serpapi_shopping.add_key(session, key)
    except InvalidKeyError as exc:
        return _keys_panel(request, session, error=str(exc), error_for="new")
    return _keys_changed(_keys_panel(request, session, notice=_saved(checked, "Chave adicionada.")))


@router.post("/serpapi/required")
def add_required_serpapi_key(
    request: Request, key: str = Form(""), session: Session = Depends(get_session)
):
    """Primeira chave, pela modal obrigatória. Deu certo: a página inteira recarrega sem a modal."""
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
    current = _key_or_404(session, key_id)
    try:
        checked = serpapi_shopping.replace_key(session, current, key)
    except InvalidKeyError as exc:
        return _keys_panel(request, session, error=str(exc), error_for=str(key_id))
    return _keys_changed(_keys_panel(request, session, notice=_saved(checked, "Chave trocada.")))


@router.post("/serpapi/keys/{key_id}/delete")
def remove_serpapi_key(request: Request, key_id: int, session: Session = Depends(get_session)):
    serpapi_shopping.remove_key(session, _key_or_404(session, key_id))
    return _keys_changed(_keys_panel(request, session, notice="Chave removida."))


@router.post("/products/{product_id}/threshold")
def set_threshold(product_id: int, pct: str = Form(...), session: Session = Depends(get_session)):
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
    """Caixa "Aceitar packs": a busca também traz pack ou só anúncio de 1 unidade. Não mexe
    nas ofertas já salvas."""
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
    """Monitorar, pausar ou comprado. back=list: devolve a lista (switch do card)."""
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
    """Tira do monitoramento; apagado de vez em 30 dias, se não for restaurado."""
    products.trash(session, _product_or_404(session, product_id))
    if back == "list":
        return _list_response(request, session, "trashed")
    return _redirect(request, "/?msg=trashed")


@router.post("/products/{product_id}/restore")
def restore(request: Request, product_id: int, session: Session = Depends(get_session)):
    products.set_status(session, _product_or_404(session, product_id), ProductStatus.paused)
    return _redirect(request, "/trash?msg=restored")


@router.post("/products/{product_id}/delete")
def delete_product(request: Request, product_id: int, session: Session = Depends(get_session)):
    """Apaga agora o produto da lixeira, com ofertas, histórico e alertas. Não tem volta."""
    product = _product_or_404(session, product_id)
    if product.status != ProductStatus.trashed:
        raise HTTPException(400, "Mova o produto para a lixeira antes de apagar.")
    if discovery.is_running(product_id):
        raise HTTPException(409, "A busca de ofertas deste produto ainda está rodando.")
    products.purge(session, product_id)
    return _redirect(request, "/trash?msg=deleted")


@router.post("/update")
def update(request: Request):
    """Botão "Atualizar agora": baixa o instalador e fecha o app, que volta atualizado."""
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
