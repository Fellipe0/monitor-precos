import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.sources import serpapi_shopping
from app.sources.base import SourceDisabled
from app.sources.serpapi_shopping import QuotaExceededError, search, usage_this_month
from helpers import FIXTURES


def load(name):
    return json.loads((FIXTURES / "json" / name).read_text(encoding="utf-8"))


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(settings, "serpapi_key", "chave-teste")
    calls = []

    def handler(request: httpx.Request):
        calls.append(dict(request.url.params))
        engine = request.url.params["engine"]
        body = load(
            "serpapi_shopping.json" if engine == "google_shopping" else "serpapi_immersive.json"
        )
        return httpx.Response(200, json=body)

    monkeypatch.setattr(
        serpapi_shopping, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


def test_keeps_only_approved_stores(session, api):
    results = search(session, "Gigabyte RTX 4060")
    by_domain = {c.store_domain: c for c in results}
    assert set(by_domain) == {"kabum.com.br", "magazineluiza.com.br", "amazon.com.br"}
    assert by_domain["kabum.com.br"].price == Decimal("1899.99")
    assert by_domain["kabum.com.br"].url.startswith("https://www.kabum.com.br/produto/475647")
    assert api[0]["gl"] == "br" and api[0]["hl"] == "pt-br"
    assert api[1]["page_token"] == "TOKEN-RTX"  # link final das lojas vem do immersive


def test_each_discovery_spends_two_searches(session, api):
    search(session, "Gigabyte RTX 4060")
    assert usage_this_month(session) == 2


def test_stops_at_monthly_limit(session, api, monkeypatch):
    monkeypatch.setattr(settings, "serpapi_monthly_limit", 1)
    results = search(session, "Gigabyte RTX 4060")  # 1ª busca passa, o immersive não
    assert {c.store_domain for c in results} == {"amazon.com.br"}  # só os links diretos
    with pytest.raises(QuotaExceededError):
        search(session, "Gigabyte RTX 4060")
    assert len(api) == 1


def test_disabled_without_key(session):
    with pytest.raises(SourceDisabled):
        search(session, "qualquer")
