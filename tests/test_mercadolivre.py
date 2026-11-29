import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.sources import mercadolivre
from app.sources.base import SourceDisabled
from helpers import FIXTURES


@pytest.fixture
def ml(monkeypatch):
    monkeypatch.setattr(settings, "ml_client_id", "app-id")
    monkeypatch.setattr(settings, "ml_client_secret", "segredo")
    monkeypatch.setattr(settings, "ml_refresh_token", "TG-refresh-1")
    monkeypatch.setattr(mercadolivre, "_token", {"access_token": None, "expires_at": 0.0})
    state = {"requests": [], "search_status": 200}

    def handler(request: httpx.Request):
        state["requests"].append(request)
        if request.url.path == "/oauth/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "APP_USR-1",
                    "expires_in": 21600,
                    "refresh_token": "TG-refresh-2",
                },
            )
        if request.url.path == "/sites/MLB/search":
            if state["search_status"] != 200:
                return httpx.Response(state["search_status"], json={"message": "forbidden"})
            body = json.loads((FIXTURES / "json" / "ml_search.json").read_text(encoding="utf-8"))
            return httpx.Response(200, json=body)
        if request.url.path == "/items/MLB1234567890":
            return httpx.Response(
                200,
                json={
                    "title": "Rtx 4060", "price": 1799.9, "condition": "new", "status": "active",
                    "available_quantity": 3, "pictures": [{"secure_url": "https://img/x.jpg"}],
                    "attributes": [{"id": "BRAND", "value_name": "Gigabyte"}],
                },
            )  # fmt: skip
        return httpx.Response(404)

    monkeypatch.setattr(
        mercadolivre,
        "_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return state


def test_search_filters_condition_and_reputation(session, ml):
    results = mercadolivre.search(session, "rtx 4060")
    assert [c.seller_name for c in results] == ["LOJA_OFICIAL", "BOM_VENDEDOR"]
    assert results[0].price == Decimal("1879.00")
    assert all(c.store_domain == "mercadolivre.com.br" for c in results)


def test_refresh_token_goes_in_body_and_new_one_is_saved(session, ml):
    mercadolivre.search(session, "rtx 4060")
    token_request = ml["requests"][0]
    assert token_request.method == "POST" and not token_request.url.query
    assert b"refresh_token=TG-refresh-1" in token_request.content
    saved = json.loads((settings.data_dir / "ml_token.json").read_text(encoding="utf-8"))
    assert saved == {"refresh_token": "TG-refresh-2"}
    assert ml["requests"][1].headers["Authorization"] == "Bearer APP_USR-1"


def test_search_403_is_ignored(session, ml):
    ml["search_status"] = 403
    assert mercadolivre.search(session, "rtx 4060") == []


def test_fetch_item_price_from_api(ml):
    data = mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1234567890-rtx-4060-_JM")
    assert data.price_cash == Decimal("1799.90")
    assert data.in_stock and data.brand == "Gigabyte"


def test_disabled_without_credentials(session):
    with pytest.raises(SourceDisabled):
        mercadolivre.search(session, "x")
    assert mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1-x") is None
