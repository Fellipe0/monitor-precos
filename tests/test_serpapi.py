import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.sources import serpapi_shopping
from app.sources.base import SourceDisabled
from app.sources.serpapi_shopping import QuotaExceededError, search, usage_this_month
from helpers import FIXTURES, store


def load(name):
    return json.loads((FIXTURES / "json" / name).read_text(encoding="utf-8"))


@pytest.fixture
def cache_hits():
    """Quantas buscas a SerpApi serviu do cache: não contam no uso real da conta."""
    return [0]


@pytest.fixture
def api(monkeypatch, cache_hits):
    monkeypatch.setattr(settings, "serpapi_key", "chave-teste")
    calls = []

    def handler(request: httpx.Request):
        if request.url.path == "/account.json":
            return httpx.Response(200, json={"this_month_usage": len(calls) - cache_hits[0]})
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


def test_every_store_enters_except_blocked(session, api):
    results = search(session, "Gigabyte RTX 4060")
    by_domain = {c.store_domain: c for c in results}
    assert set(by_domain) == {
        "kabum.com.br", "magazineluiza.com.br", "amazon.com.br", "shopee.com.br",
        "lojadesconhecida.com.br",
    }  # fmt: skip
    assert by_domain["kabum.com.br"].price == Decimal("1899.99")
    assert by_domain["kabum.com.br"].url.startswith("https://www.kabum.com.br/produto/475647")
    assert api[0]["gl"] == "br" and api[0]["hl"] == "pt-br"
    assert api[1]["page_token"] == "TOKEN-RTX"  # link final das lojas vem do immersive


def test_installment_total_and_google_range(session, api):
    by_domain = {c.store_domain: c for c in search(session, "Gigabyte RTX 4060")}
    kabum, magalu, amazon = (
        by_domain[d] for d in ("kabum.com.br", "magazineluiza.com.br", "amazon.com.br")
    )
    assert kabum.price_card == Decimal("2235.30")  # 10x de R$ 223,53
    assert magalu.price_card == Decimal("1999.00")  # sem parcelas: o preço anunciado
    assert amazon.price_card == Decimal("1949.00")  # link direto: 10x de R$ 194,90
    assert kabum.typical_prices == (Decimal("2100.00"), Decimal("2400.00"))
    assert amazon.typical_prices is None  # a faixa vem da página do produto


def test_price_range_text():
    assert serpapi_shopping.price_range("R$ 2.564-R$ 2.799") == (
        Decimal("2564.00"), Decimal("2799.00"),
    )  # fmt: skip
    assert serpapi_shopping.price_range("R$ 1.999,90") == (Decimal("1999.90"),) * 2
    assert serpapi_shopping.price_range(None) is None


def test_each_discovery_spends_two_searches(session, api):
    search(session, "Gigabyte RTX 4060")
    assert usage_this_month(session) == 2


def test_stops_at_monthly_limit(session, api, monkeypatch):
    monkeypatch.setattr(settings, "serpapi_monthly_limit", 1)
    results = search(session, "Gigabyte RTX 4060")  # 1ª busca passa, o immersive não
    assert {c.store_domain for c in results} == {"amazon.com.br", "lojadesconhecida.com.br"}
    with pytest.raises(QuotaExceededError):
        search(session, "Gigabyte RTX 4060")
    assert len(api) == 1


def test_counter_follows_real_account_usage(session, api, cache_hits):
    search(session, "Gigabyte RTX 4060")
    cache_hits[0] = 2  # a repetição veio do cache da SerpApi
    search(session, "Gigabyte RTX 4060")  # conta +2 antes da chamada e acerta depois
    assert usage_this_month(session) == 2


def test_counter_keeps_local_count_without_network(session, api, monkeypatch):
    search(session, "Gigabyte RTX 4060")

    def offline():
        def fail(request):
            raise httpx.ConnectError("sem rede")

        return httpx.Client(transport=httpx.MockTransport(fail))

    monkeypatch.setattr(serpapi_shopping, "_client", offline)
    assert serpapi_shopping.sync_usage(session) is None
    assert usage_this_month(session) == 2


def test_disabled_without_key(session):
    with pytest.raises(SourceDisabled):
        search(session, "qualquer")


def test_blocked_store_is_left_out(session, api):
    kabum = store(session, "kabum")
    kabum.enabled = False
    session.commit()
    domains = {c.store_domain for c in search(session, "Gigabyte RTX 4060")}
    assert "kabum.com.br" not in domains and "shopee.com.br" in domains
