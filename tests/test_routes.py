from decimal import Decimal

from sqlmodel import select

from app.models import MatchStatus, Offer, Product, ProductStatus
from app.services.preview import PreviewResult
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from app.web import routes
from helpers import make_offer, make_product, store


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["app"] == "price-monitor" and response.json()["db"] is True


def test_index_empty(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Nenhum produto monitorado ainda" in response.text


def test_preview_shows_product(client, session, monkeypatch):
    data = ProductData(
        title="Mouse Logitech G203", url="https://www.kabum.com.br/produto/1",
        store_domain="kabum.com.br", price_cash=Decimal("149.90"),
    )  # fmt: skip
    monkeypatch.setattr(
        routes, "preview", lambda s, url: PreviewResult(data=data, store=store(session, "kabum"))
    )
    response = client.post("/preview", data={"url": "https://www.kabum.com.br/produto/1"})
    assert response.status_code == 200
    assert "Mouse Logitech G203" in response.text and "R$ 149,90" in response.text
    assert "Monitorar" in response.text


def test_preview_reports_blocked_page(client, monkeypatch):
    def blocked(s, url):
        raise BlockedError("x")

    monkeypatch.setattr(routes, "preview", blocked)
    response = client.post("/preview", data={"url": "https://www.amazon.com.br/dp/1"})
    assert response.status_code == 200
    assert "bloqueou" in response.text


def test_preview_rejects_internal_url(client):
    response = client.post("/preview", data={"url": "http://127.0.0.1:8765/health"})
    assert "Link inválido" in response.text


def test_create_product_saves_source_offer(client, session, monkeypatch):
    monkeypatch.setattr(routes, "validate_url", lambda url: None)
    response = client.post(
        "/products",
        data={
            "url": "https://www.kabum.com.br/produto/1", "title": "Mouse Logitech G203",
            "price_cash": "149.90", "in_stock": "true", "condition": "new",
        },
        follow_redirects=False,
    )  # fmt: skip
    assert response.status_code == 303
    product = session.exec(select(Product)).one()
    offer = session.exec(select(Offer)).one()
    assert offer.match_status == MatchStatus.confirmed and offer.last_price == Decimal("149.90")
    # descoberta rodou em segundo plano (sem fontes configuradas) e calculou a referência
    assert product.reference_price == Decimal("149.90")
    page = client.get(response.headers["location"])
    assert page.status_code == 200 and "Buscando ofertas" not in page.text


def test_mark_as_purchased(client, session):
    product = make_product(session)
    response = client.post(
        f"/products/{product.id}/status",
        data={"status": "purchased"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 204 and "msg=purchased" in response.headers["HX-Redirect"]
    session.refresh(product)
    assert product.status == ProductStatus.purchased and product.purchased_at is not None


def test_confirm_pending_offer_recomputes_reference(client, session):
    product = make_product(session)
    for slug, price in [("kabum", "100"), ("magalu", "110")]:
        make_offer(session, product, slug, price)
    pending = make_offer(session, product, "amazon", "120", status=MatchStatus.pending)
    response = client.post(f"/offers/{pending.id}/match", data={"decision": "confirmed"})
    assert response.status_code == 200
    session.refresh(product)
    assert product.reference_price == Decimal("110.00")


def test_threshold_validation(client, session):
    product = make_product(session)
    assert client.post(f"/products/{product.id}/threshold", data={"pct": "abc"}).status_code == 400
    assert client.post(f"/products/{product.id}/threshold", data={"pct": "95"}).status_code == 400
    ok = client.post(
        f"/products/{product.id}/threshold", data={"pct": "7,5"}, follow_redirects=False
    )
    assert ok.status_code == 303
    session.refresh(product)
    assert product.alert_threshold_pct == Decimal("7.5")


def test_cross_site_post_is_refused(client, session):
    product = make_product(session)
    response = client.post(
        f"/products/{product.id}/status",
        data={"status": "archived"},
        headers={"Origin": "https://site-malicioso.example"},
    )
    assert response.status_code == 403


def test_foreign_host_header_is_refused(client):
    assert client.get("/", headers={"Host": "rebind.example"}).status_code == 400


def test_unknown_product_404_page(client):
    response = client.get("/products/999")
    assert response.status_code == 404 and "não encontrado" in response.text.lower()


def test_debug_route_off_by_default(client):
    assert client.post("/debug/test-notification").status_code == 404
