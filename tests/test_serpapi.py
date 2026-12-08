import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.models import SerpApiKey
from app.services import products
from app.sources import serpapi_shopping
from app.sources.base import SourceDisabled
from app.sources.serpapi_shopping import (
    InvalidKeyError,
    QuotaExceededError,
    search,
    usage_this_month,
)
from helpers import FIXTURES, store


def load(name):
    return json.loads((FIXTURES / "json" / name).read_text(encoding="utf-8"))


@pytest.fixture
def cache_hits():
    """Quantas buscas a SerpApi serviu do cache: não contam no uso real da conta."""
    return [0]


def add_keys(session, *names):
    for name in names:
        session.add(SerpApiKey(key=name))
    session.commit()


@pytest.fixture
def refused():
    """Chaves que a SerpApi recusa: 401 na conta, 429 (sem buscas no mês) na busca."""
    return set()


@pytest.fixture
def api(session, monkeypatch, cache_hits, refused):
    add_keys(session, "chave-teste-0001")
    calls = []

    def handler(request: httpx.Request):
        key = request.url.params["api_key"]
        if request.url.path == "/account.json":
            if key in refused:
                return httpx.Response(401, json={"error": "Invalid API key."})
            used = sum(c["api_key"] == key for c in calls) - cache_hits[0]
            return httpx.Response(200, json={"this_month_usage": max(used, 0)})
        if key in refused:
            return httpx.Response(429, json={"error": "Your account has run out of searches."})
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
    by_domain = {c.store_domain: c for c in results if c.url}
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


def test_google_product_without_link_comes_with_store_and_price(session, api):
    listed = [c for c in search(session, "Gigabyte RTX 4060") if not c.url]
    assert [(c.seller_name, c.price) for c in listed] == [("KaBuM!", Decimal("1899.99"))]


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
    domains = {c.store_domain for c in results if c.url}
    assert domains == {"amazon.com.br", "lojadesconhecida.com.br"}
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


def test_uses_first_key_until_its_quota_then_the_next(session, api, monkeypatch):
    add_keys(session, "chave-teste-0002")
    monkeypatch.setattr(settings, "serpapi_monthly_limit", 2)
    assert serpapi_shopping.monthly_limit(session) == 4  # a cota soma as chaves
    search(session, "Gigabyte RTX 4060")
    search(session, "Gigabyte RTX 4060")
    assert [c["api_key"] for c in api] == ["chave-teste-0001"] * 2 + ["chave-teste-0002"] * 2
    assert usage_this_month(session) == 4
    assert [r["state"] for r in serpapi_shopping.key_status(session)] == ["esgotada"] * 2
    with pytest.raises(QuotaExceededError, match="4/4"):
        search(session, "Gigabyte RTX 4060")


def test_key_out_of_searches_passes_to_the_next(session, api, refused):
    add_keys(session, "chave-teste-0002")
    refused.add("chave-teste-0001")  # a conta acabou antes do limite do app
    search(session, "Gigabyte RTX 4060")
    assert {c["api_key"] for c in api} == {"chave-teste-0002"}
    states = [r["state"] for r in serpapi_shopping.key_status(session)]
    assert states == ["esgotada", "em uso"]


def test_each_key_opens_more_product_slots(session):
    assert products.max_monitoring(session) == products.MONITORING_PER_KEY  # sem chave: 1
    add_keys(session, "chave-a-0000000001", "chave-b-0000000002")
    assert products.max_monitoring(session) == 2 * products.MONITORING_PER_KEY


def test_add_key_checks_format_duplicates_and_serpapi(session, api, refused):
    with pytest.raises(InvalidKeyError, match="não parece"):
        serpapi_shopping.add_key(session, "abc 123")
    with pytest.raises(InvalidKeyError, match="já está"):
        serpapi_shopping.add_key(session, "  chave-teste-0001 ")
    refused.add("chave-recusada-99")
    with pytest.raises(InvalidKeyError, match="recusou"):
        serpapi_shopping.add_key(session, "chave-recusada-99")
    assert serpapi_shopping.add_key(session, "chave-nova-000042") is True
    keys = [k.key for k in serpapi_shopping.keys(session)]
    assert keys == ["chave-teste-0001", "chave-nova-000042"]


def test_add_key_without_network_saves_unchecked(session, monkeypatch):
    def offline():
        def fail(request):
            raise httpx.ConnectError("sem rede")

        return httpx.Client(transport=httpx.MockTransport(fail))

    monkeypatch.setattr(serpapi_shopping, "_client", offline)
    assert serpapi_shopping.add_key(session, "chave-sem-rede-01") is False
    assert serpapi_shopping.enabled(session)


def test_replace_keeps_place_and_remove_drops_count(session, api):
    search(session, "Gigabyte RTX 4060")
    first = serpapi_shopping.keys(session)[0]
    serpapi_shopping.replace_key(session, first, "chave-trocada-0001")
    assert serpapi_shopping.keys(session)[0].id == first.id
    assert usage_this_month(session) == 0  # conta nova: o uso vem da SerpApi
    serpapi_shopping.remove_key(session, first)
    assert not serpapi_shopping.enabled(session) and usage_this_month(session) == 0


def test_choose_says_which_google_products_to_open(session, api, monkeypatch):
    original = serpapi_shopping._call

    def with_pack_first(session, params):
        data = original(session, params)
        if params["engine"] == "google_shopping":
            pack = dict(data["shopping_results"][0], title="RTX 4060 Eagle Pack com 3",
                        immersive_product_page_token="TOKEN-PACK")  # fmt: skip
            data["shopping_results"].insert(0, pack)
        return data

    monkeypatch.setattr(serpapi_shopping, "_call", with_pack_first)
    search(session, "Gigabyte RTX 4060")
    assert api[1]["page_token"] == "TOKEN-PACK"  # sem escolha: o primeiro com várias lojas
    cards = []
    search(session, "Gigabyte RTX 4060", choose=lambda c: cards.extend(c) or [1, 0])
    assert [c.title for c in cards] == [
        "RTX 4060 Eagle Pack com 3", "Placa de Vídeo Gigabyte RTX 4060 Eagle OC 8GB",
    ]  # fmt: skip
    assert cards[0].several and cards[0].source
    assert [c["page_token"] for c in api[3:]] == ["TOKEN-RTX", "TOKEN-PACK"]  # +1 busca cada


MAGALU_PAGE = "https://www.magazineluiza.com.br/cooktop-dako-select/p/dk40ahc5j6/ed/ck5b/"


@pytest.fixture
def google(session, monkeypatch):
    """Busca comum do Google (engine=google): devolve os resultados postos em `results`."""
    add_keys(session, "chave-teste-0001")
    state = {"results": [], "calls": []}

    def handler(request: httpx.Request):
        state["calls"].append(dict(request.url.params))
        return httpx.Response(200, json={"organic_results": state["results"]})

    monkeypatch.setattr(
        serpapi_shopping, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return state


def organic(link, price=None, extensions=None, where="bottom"):
    snippet = {where: {"detected_extensions": {"price": price} if price else {},
                       "extensions": extensions or []}}  # fmt: skip
    return {"link": link, "title": "Cooktop Dako Select", "rich_snippet": snippet}


def test_price_of_a_store_link_comes_from_the_google_result_of_that_page(session, google):
    google["results"] = [
        organic("https://www.casasbahia.com.br/outro/p/1", price=1999.0),
        organic(MAGALU_PAGE + "?seller_id=x", price=2499.9),
    ]
    price = serpapi_shopping.link_price(session, MAGALU_PAGE, "Cooktop Dako Select")
    assert price == Decimal("2499.90")
    (call,) = google["calls"]
    assert call["engine"] == "google" and call["gl"] == "br"
    assert call["q"] == "Cooktop Dako Select site:magazineluiza.com.br"
    assert usage_this_month(session) == 1  # 1 busca da cota por link


def test_price_written_only_in_the_google_snippet_text_is_read(session, google):
    google["results"] = [
        organic(MAGALU_PAGE, extensions=["Em estoque", "R$ 2.499,00"], where="top")
    ]
    assert serpapi_shopping.link_price(session, MAGALU_PAGE, "Cooktop") == Decimal("2499.00")


@pytest.mark.parametrize(
    "results",
    [
        [],  # o Google não achou a página
        [organic(MAGALU_PAGE)],  # achou, mas sem preço no resultado
        [organic("https://www.magazineluiza.com.br/outro-produto/p/zz/", price=99.0)],
    ],
)
def test_link_without_price_in_google_gives_no_price(session, google, results):
    google["results"] = results
    assert serpapi_shopping.link_price(session, MAGALU_PAGE, "Cooktop") is None


def test_link_price_without_serpapi_key_does_not_search(session):
    assert serpapi_shopping.link_price(session, MAGALU_PAGE, "Cooktop") is None
