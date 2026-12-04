"""Histórico: valor médio dia a dia, mudanças por site e o gráfico (média × mais barata)."""

from datetime import timedelta
from decimal import Decimal

from app.models import utcnow
from app.services import history, pricing
from helpers import make_offer, make_product, snapshot


def days_ago(n: int):
    return utcnow() - timedelta(days=n)


def setup(session):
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
    product, *_ = setup(session)
    days = pricing.daily_history(session, product.id)
    assert [d.stores_median for d in days] == [Decimal("1100.00"), Decimal("1100.00"),
                                             Decimal("1050.00")]  # fmt: skip
    assert [d.reference for d in days] == [Decimal("1100.00"), Decimal("1100.00"),
                                           Decimal("1083.33")]  # fmt: skip
    assert pricing.compute_reference(session, product.id) == Decimal("1083.33")


def test_chart_has_the_average_and_todays_cheapest_store(session):
    product, *_ = setup(session)
    data = history.build(session, product, None, "all")
    assert data["best_store"] == "Amazon"
    best, avg = data["chart"]["series"]
    assert (best["key"], avg["key"]) == ("best", "avg")
    assert best["end"]["label"] == "R$ 900" and avg["end"]["label"] == "R$ 1.083,33"
    assert len(data["chart"]["points"]) == 3 and best["path"].count("L") == 2


def test_site_history_lists_only_changes(session):
    product, amazon, _ = setup(session)
    data = history.build(session, product, amazon.store_id, "all")
    prices = [(r["snapshot"].price, r["delta"]) for r in data["changes"]]
    assert prices == [(Decimal("900.00"), Decimal("-10.0")), (Decimal("1000.00"), None)]
    assert data["lowest"]["price"] == Decimal("900.00") and data["lowest"]["store"] == "Amazon"
    assert data["highest"]["store"] == "Magalu"


def test_period_filter(session):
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
    product, amazon, _ = setup(session)
    html = client.get(f"/products/{product.id}/history?store={amazon.store_id}&period=30").text
    table = html.split("Por site")[1]
    assert "Amazon" in table and "Magalu" not in table
    assert 'class="line line-best"' in html and 'class="line line-avg"' in html
    page = client.get(f"/products/{product.id}").text
    assert "Histórico de preços" in page and "Menor preço já visto" in page
