"""Telas: lista de produtos, cadastro com preview, detalhe, confirmação de ofertas e ações."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, col, func, select

from app import db, scheduler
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
    ProductStatus,
    Store,
    utcnow,
)
from app.money import brl, parse_price
from app.services import discovery, monitor, notifier, pricing
from app.services.preview import preview
from app.sources import find_store, serpapi_shopping
from app.sources.base import ParseError
from app.sources.fetcher import BlockedError, FetchError, InvalidUrlError, validate_url

TEMPLATES = Path(__file__).parent / "templates"

MESSAGES = {
    "created": "Produto salvo. Buscando o mesmo item nas outras lojas…",
    "purchased": "Marcado como comprado: o monitoramento deste produto terminou.",
    "archived": "Produto arquivado.",
    "monitoring": "Monitoramento reativado.",
    "threshold": "Limiar de alerta atualizado.",
    "no_store": "Loja fora da lista: o produto foi salvo, mas o link de origem não é monitorado.",
}
STATUS_LABELS = {
    ProductStatus.monitoring: "Monitorando",
    ProductStatus.purchased: "Comprado",
    ProductStatus.archived: "Arquivado",
}


def _localtime(value: datetime | None) -> str:
    return value.astimezone().strftime("%d/%m/%Y %H:%M") if value else "—"


def _header(request: Request) -> dict:
    with db.new_session() as session:
        used = serpapi_shopping.usage_this_month(session)
    return {
        "serpapi_on": serpapi_shopping.enabled(),
        "serpapi_used": used,
        "serpapi_limit": settings.serpapi_monthly_limit,
        "last_check": scheduler.last_check(),
        "flash": MESSAGES.get(request.query_params.get("msg", "")),
        "status_labels": STATUS_LABELS,
    }


templates = Jinja2Templates(directory=TEMPLATES, context_processors=[_header])
templates.env.filters["brl"] = brl
templates.env.filters["localtime"] = _localtime

router = APIRouter()


def _product_or_404(session: Session, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Produto não encontrado")
    return product


def _card(session: Session, product: Product) -> dict:
    prices = session.exec(
        select(Offer.last_price).where(
            Offer.product_id == product.id,
            Offer.is_active,
            col(Offer.match_status).in_(VALID_MATCH),
            col(Offer.last_price).is_not(None),
        )
    ).all()
    best = min(prices) if prices else None
    discount = None
    if best is not None and product.reference_price:
        discount = (product.reference_price - best) / product.reference_price * 100
    return {"product": product, "best": best, "discount": discount}


@router.get("/")
def index(
    request: Request,
    status: ProductStatus = ProductStatus.monitoring,
    session: Session = Depends(get_session),
):
    products = session.exec(
        select(Product).where(Product.status == status).order_by(col(Product.id).desc())
    ).all()
    cards = [_card(session, p) for p in products]
    if status == ProductStatus.monitoring:  # maior desconto primeiro
        cards.sort(key=lambda c: c["discount"] if c["discount"] is not None else -1e9, reverse=True)
    counts = dict(session.exec(select(Product.status, func.count()).group_by(Product.status)).all())
    return templates.TemplateResponse(
        request, "index.html", {"cards": cards, "status": status, "counts": counts}
    )


@router.post("/preview")
def preview_product(
    request: Request, url: str = Form(...), session: Session = Depends(get_session)
):
    url, result, error = url.strip(), None, None
    try:
        result = preview(session, url)
        if result.data.price_cash is None:
            error = "Achei o produto, mas a página não mostra o preço à vista."
    except InvalidUrlError as exc:
        error = f"Link inválido: {exc}"
    except BlockedError:
        error = "A loja bloqueou a leitura desta página. Tente de novo em alguns minutos."
    except (FetchError, httpx.HTTPError) as exc:
        error = f"Não deu para abrir a página: {exc}"
    except ParseError as exc:
        error = str(exc)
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
):
    try:
        validate_url(url)
    except InvalidUrlError as exc:
        raise HTTPException(400, str(exc)) from exc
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
    store = find_store(session, url)
    if store is not None:
        price = parse_price(price_cash)
        offer = Offer(
            product_id=product.id,
            store_id=store.id,
            url=url,
            title=product.title,
            seller_name=seller_name.strip() or None,
            condition=condition if condition in Condition.__members__ else Condition.new,
            match_status=MatchStatus.confirmed,  # é o próprio produto escolhido
            match_score=1.0,
            last_price=price,
            last_checked_at=utcnow() if price else None,
        )
        session.add(offer)
        session.flush()
        if price:
            session.add(
                PriceSnapshot(
                    offer_id=offer.id,
                    price_cash=price,
                    price_card=parse_price(price_card),
                    in_stock=in_stock,
                )
            )
    session.commit()
    discovery.reserve(product.id)
    background.add_task(discovery.run_reserved, product.id)
    msg = "created" if store else "no_store"
    return RedirectResponse(f"/products/{product.id}?msg={msg}", status_code=303)


def _product_context(session: Session, product: Product) -> dict:
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    offers = session.exec(select(Offer).where(Offer.product_id == product.id)).all()
    rows = []
    for offer in offers:
        if offer.match_status in (MatchStatus.rejected, MatchStatus.pending):
            continue
        snapshot = pricing.latest_snapshot(session, offer.id)
        rows.append({"offer": offer, "store": stores[offer.store_id], "snapshot": snapshot})
    rows.sort(key=lambda r: (not r["offer"].is_active, r["offer"].last_price or Decimal("1e12")))
    pending = [
        {
            "offer": o,
            "store": stores[o.store_id],
            "reasons": discovery.match_reasons(product, o),
        }
        for o in offers
        if o.match_status == MatchStatus.pending
    ]
    offer_ids = [o.id for o in offers]
    alerts = session.exec(
        select(Alert).where(Alert.product_id == product.id).order_by(col(Alert.sent_at).desc())
    ).all()[:10]
    history = session.exec(
        select(PriceSnapshot)
        .where(col(PriceSnapshot.offer_id).in_(offer_ids))
        .order_by(col(PriceSnapshot.captured_at).desc())
        .limit(20)
    ).all()
    offers_by_id = {o.id: o for o in offers}
    return {
        "product": product,
        "rows": rows,
        "pending": pending,
        "alerts": alerts,
        "history": history,
        "offers_by_id": offers_by_id,
        "stores": stores,
        "searching": discovery.is_running(product.id),
    }


@router.get("/products/{product_id}")
def product_page(request: Request, product_id: int, session: Session = Depends(get_session)):
    product = _product_or_404(session, product_id)
    return templates.TemplateResponse(request, "product.html", _product_context(session, product))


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


def _check_in_background(product_id: int) -> None:
    with db.new_session() as session:
        monitor.check_product(session, product_id)


@router.post("/products/{product_id}/check")
def check_now(
    request: Request,
    product_id: int,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
):
    product = _product_or_404(session, product_id)
    if product.status != ProductStatus.monitoring:
        message = "Só produtos em monitoramento são verificados."
    else:
        background.add_task(_check_in_background, product_id)
        message = "Verificação iniciada. Recarregue a página em alguns segundos."
    return templates.TemplateResponse(request, "partials/notice.html", {"message": message})


@router.post("/products/{product_id}/status")
def set_status(
    request: Request,
    product_id: int,
    status: ProductStatus = Form(...),
    session: Session = Depends(get_session),
):
    product = _product_or_404(session, product_id)
    product.status = status
    product.purchased_at = utcnow() if status == ProductStatus.purchased else None
    session.add(product)
    session.commit()
    target = f"/products/{product_id}?msg={status.value}"
    if request.headers.get("hx-request"):  # botão HTMX: o navegador recarrega a página toda
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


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
