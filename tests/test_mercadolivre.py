"""Testes da fonte Mercado Livre (API oficial)."""

import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.sources import mercadolivre
from app.sources.base import SourceDisabled
from helpers import FIXTURES, html


@pytest.fixture
def ml(monkeypatch):
    """API do Mercado Livre simulada, com credenciais configuradas.

    Args:
        monkeypatch: Fixture do pytest para trocar configurações e cliente.

    Returns:
        Estado da simulação: requisições feitas e o status da busca.
    """
    monkeypatch.setattr(settings, "ml_client_id", "app-id")
    monkeypatch.setattr(settings, "ml_client_secret", "segredo")
    monkeypatch.setattr(settings, "ml_refresh_token", "TG-refresh-1")
    monkeypatch.setattr(mercadolivre, "_token", {"access_token": None, "expires_at": 0.0})
    state = {"requests": [], "search_status": 200}

    def handler(request: httpx.Request):
        """Responde token, busca e anúncio de teste; o resto é 404.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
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
    """A busca só traz anúncio novo de vendedor bem avaliado."""
    results = mercadolivre.search(session, "rtx 4060")
    assert [c.seller_name for c in results] == ["LOJA_OFICIAL", "BOM_VENDEDOR"]
    assert results[0].price == Decimal("1879.00")
    assert all(c.store_domain == "mercadolivre.com.br" for c in results)


def test_refresh_token_goes_in_body_and_new_one_is_saved(session, ml):
    """O refresh token vai no corpo, e o novo é salvo."""
    mercadolivre.search(session, "rtx 4060")
    token_request = ml["requests"][0]
    assert token_request.method == "POST" and not token_request.url.query
    assert b"refresh_token=TG-refresh-1" in token_request.content
    saved = json.loads((settings.data_dir / "ml_token.json").read_text(encoding="utf-8"))
    assert saved == {"refresh_token": "TG-refresh-2"}
    assert ml["requests"][1].headers["Authorization"] == "Bearer APP_USR-1"


def test_search_403_is_ignored(session, ml):
    """Busca recusada com 403 é ignorada nesta rodada."""
    ml["search_status"] = 403
    assert mercadolivre.search(session, "rtx 4060") == []


def test_fetch_item_price_from_api(ml):
    """O preço do anúncio vem da API."""
    data = mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1234567890-rtx-4060-_JM")
    assert data.price_cash == Decimal("1799.90")
    assert data.in_stock and data.brand == "Gigabyte"


def test_disabled_without_credentials(session):
    """Sem credenciais, a fonte fica desligada."""
    with pytest.raises(SourceDisabled):
        mercadolivre.search(session, "x")
    assert mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1-x") is None


def ml_api(monkeypatch, routes):
    """ML com credenciais e respostas escolhidas pelo teste.

    Args:
        monkeypatch: Fixture do pytest para trocar configurações e cliente.
        routes: {caminho: [respostas...]}; a última se repete.

    Returns:
        Lista com os caminhos chamados, em ordem.
    """
    monkeypatch.setattr(settings, "ml_client_id", "app-id")
    monkeypatch.setattr(settings, "ml_client_secret", "segredo")
    monkeypatch.setattr(settings, "ml_refresh_token", "TG-refresh-1")
    monkeypatch.setattr(mercadolivre, "_token", {"access_token": None, "expires_at": 0.0})
    calls = []

    def handler(request: httpx.Request):
        """Devolve a próxima resposta do caminho; sem resposta, 404.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        calls.append(request.url.path)
        answers = routes.get(request.url.path)
        if not answers:
            return httpx.Response(404)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(
        mercadolivre, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


TOKEN = httpx.Response(200, json={"access_token": "A", "expires_in": 21600})


def test_access_token_is_reused_until_it_expires(session, monkeypatch):
    """O token de acesso é reaproveitado até vencer."""
    calls = ml_api(monkeypatch, {
        "/oauth/token": [TOKEN], "/sites/MLB/search": [httpx.Response(200, json={})],
    })  # fmt: skip
    mercadolivre.search(session, "a")
    mercadolivre.search(session, "b")
    assert calls.count("/oauth/token") == 1


def test_expired_token_is_renewed_once(session, monkeypatch):
    """Token vencido (401) é renovado uma vez e a chamada se repete."""
    calls = ml_api(monkeypatch, {
        "/oauth/token": [TOKEN],
        "/sites/MLB/search": [httpx.Response(401), httpx.Response(200, json={"results": []})],
    })  # fmt: skip
    assert mercadolivre.search(session, "a") == []
    assert calls == ["/oauth/token", "/sites/MLB/search", "/oauth/token", "/sites/MLB/search"]


def test_refused_refresh_token_disables_the_source(session, monkeypatch):
    """Refresh token recusado desliga a fonte."""
    ml_api(monkeypatch, {"/oauth/token": [httpx.Response(400, json={"error": "invalid_grant"})]})
    with pytest.raises(SourceDisabled, match="refresh token"):
        mercadolivre.search(session, "a")
    # Na leitura de preço, a falha só faz o app ler a página.
    assert mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1234567890-x") is None


def test_saved_refresh_token_wins_over_env(monkeypatch):
    """O refresh token salvo vale mais que o do .env."""
    monkeypatch.setattr(settings, "ml_refresh_token", "do-env")
    assert mercadolivre._stored_refresh_token() == "do-env"
    (settings.data_dir / "ml_token.json").write_text('{"refresh_token": "salvo"}')
    assert mercadolivre._stored_refresh_token() == "salvo"


@pytest.mark.parametrize(
    ("item", "ok"),
    [
        ({"official_store_id": 12}, True),
        ({"seller": {"seller_reputation": {"power_seller_status": "gold"}}}, True),
        ({"seller": {"seller_reputation": {"level_id": "4_light_green"}}}, True),
        ({"seller": {"seller_reputation": {"level_id": "3_yellow"}}}, False),
        ({"seller": {"seller_reputation": {}}}, False),
        ({}, False),
    ],
)
def test_seller_reputation(item, ok):
    """Loja oficial, MercadoLíder e nível mínimo de reputação passam; o resto não."""
    assert mercadolivre._reputation_ok(item) is ok


def test_fetch_catalog_product_uses_buy_box(monkeypatch):
    """Produto de catálogo usa o preço do vendedor em destaque."""
    ml_api(monkeypatch, {
        "/oauth/token": [TOKEN],
        "/products/MLB123456": [httpx.Response(200, json={
            "name": "Rtx 4060",
            "buy_box_winner": {"price": 1700, "condition": "new"},
            "pictures": [{"url": "https://img/p.jpg"}],
            "attributes": [{"id": "GTIN", "value_name": "4710"}],
        })],
    })  # fmt: skip
    data = mercadolivre.fetch("https://www.mercadolivre.com.br/rtx-4060/p/MLB123456")
    assert data.price_cash == Decimal("1700.00") and data.in_stock
    assert data.gtin == "4710" and data.image_url == "https://img/p.jpg"


def test_catalog_without_seller_is_out_of_stock(monkeypatch):
    """Catálogo sem vendedor em destaque está fora de estoque."""
    ml_api(monkeypatch, {
        "/oauth/token": [TOKEN],
        "/products/MLB123456": [httpx.Response(200, json={"name": "Rtx"})],
    })  # fmt: skip
    data = mercadolivre.fetch("https://www.mercadolivre.com.br/rtx/p/MLB123456")
    assert not data.in_stock and data.price_cash is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.mercadolivre.com.br/rtx/p/MLB123456",  # catálogo que não existe
        "https://produto.mercadolivre.com.br/MLB-1234567890-x",  # anúncio que não existe
        "https://www.mercadolivre.com.br/ofertas",  # sem código de produto
    ],
)
def test_fetch_without_api_answer_reads_page(monkeypatch, url):
    """Sem resposta da API, o app lê a página."""
    ml_api(monkeypatch, {"/oauth/token": [TOKEN]})
    assert mercadolivre.fetch(url) is None


def test_inactive_item_is_out_of_stock(monkeypatch):
    """Anúncio inativo está fora de estoque."""
    ml_api(monkeypatch, {
        "/oauth/token": [TOKEN],
        "/items/MLB1234567890": [httpx.Response(200, json={
            "title": "Rtx", "price": 10, "status": "paused", "available_quantity": 3,
            "thumbnail": "https://img/t.jpg",
        })],
    })  # fmt: skip
    data = mercadolivre.fetch("https://produto.mercadolivre.com.br/MLB-1234567890-x")
    assert not data.in_stock and data.image_url == "https://img/t.jpg"


def test_page_is_read_like_any_store():
    """A página do Mercado Livre é lida como a de qualquer loja."""
    data = mercadolivre.parse(html("multi_offer_pix.html"), "https://www.mercadolivre.com.br/x")
    assert data.title
