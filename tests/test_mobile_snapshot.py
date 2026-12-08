"""Testes da lista que vai para o celular."""

import json
from datetime import timedelta
from decimal import Decimal

from app.mobile import snapshot as mobile_snapshot
from app.models import MatchStatus, ProductStatus, utcnow
from app.services import history
from helpers import make_offer, make_product, snapshot, store


def test_list_brings_cheapest_store_and_deviation_from_average(session):
    """A lista traz a loja mais barata e o desvio do valor médio."""
    product = make_product(session, title="Lava-louças", reference_price=Decimal("200.00"))
    make_offer(session, product, "kabum", price="190.00")
    make_offer(session, product, "amazon", price="250.00")

    data = mobile_snapshot.build(session)

    item = data["products"][0]
    assert item["title"] == "Lava-louças"
    assert item["best"]["price"] == "190.00"
    assert item["best"]["store"] == "Kabum"
    assert item["reference"] == "200.00"
    assert item["deviation"] == "-5.0"


def test_offers_cheapest_first_with_link_and_deviation(session):
    """As ofertas vêm da mais barata para a mais cara, com link e desvio."""
    product = make_product(session, reference_price=Decimal("100.00"))
    make_offer(session, product, "amazon", price="120.00", url="https://www.amazon.com.br/x")
    make_offer(session, product, "kabum", price="95.00", url="https://www.kabum.com.br/x")

    offers = mobile_snapshot.build(session)["products"][0]["offers"]

    assert [o["store"] for o in offers] == ["Kabum", "Amazon"]
    assert offers[0] == {
        "store": "Kabum",
        "price": "95.00",
        "url": "https://www.kabum.com.br/x",
        "deviation": "-5.0",
        "checked_at": offers[0]["checked_at"],
    }
    assert isinstance(offers[0]["checked_at"], float)


def test_rejected_pending_inactive_and_blocked_store_offers_stay_out(session):
    """Ofertas rejeitadas, pendentes, inativas ou de loja bloqueada ficam de fora."""
    product = make_product(session)
    make_offer(session, product, "kabum", price="100.00")
    make_offer(session, product, "amazon", price="50.00", status=MatchStatus.rejected)
    make_offer(session, product, "amazon", price="51.00", status=MatchStatus.pending)
    make_offer(session, product, "amazon", price="52.00", is_active=False)
    blocked = store(session, "magalu")
    blocked.enabled = False
    session.add(blocked)
    session.commit()
    make_offer(session, product, "magalu", price="10.00")

    offers = mobile_snapshot.build(session)["products"][0]["offers"]

    assert [o["price"] for o in offers] == ["100.00"]


def test_trashed_products_stay_out_and_monitoring_comes_first(session):
    """Produtos da lixeira ficam de fora e os monitorados vêm primeiro."""
    make_product(session, title="Pausado", status=ProductStatus.paused)
    make_product(session, title="Na lixeira", status=ProductStatus.trashed)
    make_product(session, title="Monitorando")

    titles = [p["title"] for p in mobile_snapshot.build(session)["products"]]

    assert titles == ["Monitorando", "Pausado"]


def test_product_without_prices_still_shows_up(session):
    """Produto sem preço aparece mesmo assim."""
    make_product(session, title="Sem ofertas")

    item = mobile_snapshot.build(session)["products"][0]

    assert item["best"] is None
    assert item["offers"] == []
    assert item["deviation"] is None


def test_history_is_the_same_chart_as_the_pc(session):
    """O histórico do celular é o mesmo gráfico do PC.

    Valor médio e a loja mais barata hoje, com o preço que valia nela em cada dia: as
    mesmas duas linhas do gráfico da página do produto no PC.
    """
    product = make_product(session)
    today = utcnow()
    cheap = make_offer(session, product, "kabum", price="100.00", checked_at=today - timedelta(2))
    other = make_offer(session, product, "amazon", price="80.00", checked_at=today - timedelta(2))
    snapshot(session, cheap, "90.00", at=today - timedelta(days=1))
    snapshot(session, other, "130.00", at=today)  # a Amazon subiu: a mais barata hoje é a Kabum
    cheap.last_price, other.last_price = Decimal("90.00"), Decimal("130.00")
    session.commit()

    item = mobile_snapshot.build(session)["products"][0]
    pc = history.build(session, product, None, "all")

    assert item["chart_store"] == pc["best_store"] == "Kabum"
    pc_lines = {s["key"]: s["values"] for s in pc["chart"]["series"]}
    assert [h["d"] for h in item["history"]] == [
        (today - timedelta(days=n)).date().isoformat() for n in (2, 1, 0)
    ]
    assert [h["best"] for h in item["history"]] == [str(v) for v in pc_lines["best"]]
    assert [h["avg"] for h in item["history"]] == [str(v) for v in pc_lines["avg"]]
    assert [h["best"] for h in item["history"]] == ["100.00", "90.00", "90.00"]


def test_history_day_without_price_in_the_cheapest_store_has_no_point(session):
    """Dia sem preço na loja mais barata fica sem ponto no gráfico."""
    product = make_product(session)
    today = utcnow()
    old = make_offer(session, product, "amazon", price="120.00", checked_at=today - timedelta(3))
    make_offer(session, product, "kabum", price="100.00", checked_at=today)
    snapshot(session, old, "120.00", at=today - timedelta(days=3))

    history_ = mobile_snapshot.build(session)["products"][0]["history"]

    assert history_[0]["best"] is None  # a Kabum ainda não existia
    assert history_[-1]["best"] == "100.00"


def test_history_goes_back_a_year_like_the_pc_all_period(session):
    """O histórico vai até um ano atrás, como o "Tudo" do PC."""
    product = make_product(session)
    offer = make_offer(
        session, product, "kabum", price="100.00", checked_at=utcnow() - timedelta(500)
    )
    for days_ago in range(495, -1, -5):
        snapshot(session, offer, "100.00", at=utcnow() - timedelta(days=days_ago))

    history_ = mobile_snapshot.build(session)["products"][0]["history"]

    assert len(history_) == 366
    assert history_[-1]["d"] == utcnow().date().isoformat()


def test_snapshot_has_check_time_typical_range_and_alert_trigger(session):
    """A lista traz a última verificação, a faixa do Google e o gatilho do alerta."""
    product = make_product(
        session,
        typical_price_low=Decimal("80.00"),
        typical_price_high=Decimal("120.00"),
        alert_threshold_pct=Decimal("5"),
    )
    make_offer(session, product, "kabum", price="100.00")

    data = mobile_snapshot.build(session)

    assert data["v"] == 1
    assert data["generated_at"] > 0
    assert data["last_check_at"] is None or data["last_check_at"] > 0
    item = data["products"][0]
    assert item["typical"] == ["80.00", "120.00"]
    assert item["threshold"] == "5"
    assert item["status"] == "monitoring"


def test_snapshot_never_carries_api_keys(session, monkeypatch):
    """A lista nunca leva chaves de API."""
    from app.config import settings

    monkeypatch.setattr(settings, "serpapi_key", "chave-secreta-123")
    make_offer(session, make_product(session), "kabum", price="100.00")

    assert "chave-secreta-123" not in json.dumps(mobile_snapshot.build(session))


def test_digest_changes_only_when_content_changes(session):
    """O resumo da lista só muda quando o conteúdo muda."""
    product = make_product(session)
    make_offer(session, product, "kabum", price="100.00")
    first = mobile_snapshot.build(session)
    again = mobile_snapshot.build(session)
    make_offer(session, product, "amazon", price="90.00")
    changed = mobile_snapshot.build(session)

    assert mobile_snapshot.digest(first) == mobile_snapshot.digest(again)
    assert mobile_snapshot.digest(first) != mobile_snapshot.digest(changed)
