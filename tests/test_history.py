"""Histórico: valor médio dia a dia, mudanças por site e o gráfico (média × mais barata)."""

from datetime import timedelta
from decimal import Decimal

from app.models import utcnow
from app.services import history, pricing
from helpers import make_offer, make_product, snapshot


def days_ago(n: int):
    """Momento de N dias atrás.

    Args:
        n: Número de dias.

    Returns:
        Agora menos N dias, em UTC.
    """
    return utcnow() - timedelta(days=n)


def setup(session):
    """Produto com histórico em duas lojas: Amazon cai de 1000 para 900; Magalu a 1200.

    Args:
        session: Sessão do banco.

    Returns:
        (produto, oferta da Amazon, oferta da Magalu).
    """
    product = make_product(session, title="Forno Midea 80L")
    amazon = make_offer(session, product, "amazon", price=None)
    magalu = make_offer(session, product, "magalu", price=None)
    for n, price in [(2, "1000"), (1, "1000"), (0, "900")]:  # repetida em 1 não é mudança
        snapshot(session, amazon, price, at=days_ago(n))
    snapshot(session, magalu, "1200", at=days_ago(2))
    for offer, price in [(amazon, "900"), (magalu, "1200")]:
        offer.last_price = Decimal(price)
    session.commit()
    return product, amazon, magalu


def test_valor_medio_day_by_day(session):
    """O valor médio é a média das medianas diárias das lojas."""
    product, *_ = setup(session)
    days = pricing.daily_history(session, product.id)
    assert [d.stores_median for d in days] == [Decimal("1100.00"), Decimal("1100.00"),
                                             Decimal("1050.00")]  # fmt: skip
    assert [d.reference for d in days] == [Decimal("1100.00"), Decimal("1100.00"),
                                           Decimal("1083.33")]  # fmt: skip
    assert pricing.compute_reference(session, product.id) == Decimal("1083.33")


def test_chart_opens_with_the_lowest_price_of_each_day_and_the_average(session):
    """O gráfico abre com o menor preço de cada dia (entre as lojas) e o valor médio."""
    product, *_ = setup(session)
    data = history.build(session, product, None, "all")
    assert data["best_store"] == "Amazon"
    best, avg = data["chart"]["series"]
    assert (best["key"], best["name"], avg["key"]) == ("best", "Menor preço do dia", "avg")
    assert [r["rows"][0]["value"] for r in data["chart"]["points"]] == [
        "R$ 1.000,00", "R$ 1.000,00", "R$ 900,00",
    ]  # fmt: skip
    assert best["end"]["label"] == "R$ 900" and avg["end"]["label"] == "R$ 1.083,33"
    assert len(data["chart"]["points"]) == 3 and best["path"].count("L") == 2


def test_by_store_chart_has_a_line_per_store_and_the_average(session):
    """O "Por loja" tem uma linha por loja (a mais barata hoje primeiro) e o valor médio."""
    product, *_ = setup(session)
    data = history.build(session, product, None, "all")
    series = data["store_chart"]["series"]
    assert [(s["key"], s["name"]) for s in series] == [
        ("avg", "Valor médio"), ("s1", "Amazon"), ("s2", "Magalu"),
    ]  # fmt: skip
    assert series[1]["end"]["label"] == "R$ 900"
    assert series[2]["end"]["label"] is None
    assert data["store_chart_narrow"]["size"] == "narrow"


def test_site_history_lists_only_changes(session):
    """A tabela por site lista só as mudanças de preço, com a variação."""
    product, amazon, _ = setup(session)
    data = history.build(session, product, amazon.store_id, "all")
    prices = [(r["snapshot"].price, r["delta"]) for r in data["changes"]]
    assert prices == [(Decimal("900.00"), Decimal("-10.0")), (Decimal("1000.00"), None)]
    assert data["lowest"]["price"] == Decimal("900.00") and data["lowest"]["store"] == "Amazon"
    assert data["highest"]["store"] == "Magalu"


def test_period_filter(session):
    """O filtro de período limita os dias mostrados."""
    product, *_ = setup(session)
    data = history.build(session, product, None, "7")
    assert len(data["days"]) == 3
    old = make_product(session, title="Sem preço recente")
    offer = make_offer(session, old, "kabum", price=None)
    snapshot(session, offer, "500", at=days_ago(40))
    assert history.build(session, old, None, "7")["days"] == []  # sem leitura há 3 semanas: sai
    assert len(history.build(session, old, None, "30")["days"]) == 11  # do dia -29 ao -19
    snapshot(session, offer, "480", at=days_ago(10))
    recent = history.build(session, old, None, "7")
    assert len(recent["days"]) == 7  # o preço de 10 dias atrás continua valendo
    assert history.build(session, old, None, "30")["chart"] is not None


def test_history_route_filters_by_store(client, session):
    """A rota do histórico filtra a tabela pela loja escolhida."""
    product, amazon, _ = setup(session)
    html = client.get(f"/products/{product.id}/history?store={amazon.store_id}&period=30").text
    table = html.split("Por site")[1]
    assert "Amazon" in table and "Magalu" not in table
    assert 'class="line line-best"' in html and 'class="line line-avg"' in html
    lowest = html[html.index('data-view="lowest"') : html.index('data-view="stores"')]
    assert "line-s1" not in lowest
    assert 'data-view="stores" hidden' in html
    assert "Por loja" in html and "Menor preço e média" in html
    assert 'class="line line-s1"' in html and 'class="line line-s2"' in html
    page = client.get(f"/products/{product.id}").text
    assert "Histórico de preços" in page and "Menor preço já visto" in page
