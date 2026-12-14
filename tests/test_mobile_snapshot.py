"""Testes da lista que vai para o celular."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest

from app.mobile import snapshot as mobile_snapshot
from app.models import FlightQuote, FlightStatus, MatchStatus, ProductStatus, utcnow
from app.services import history
from helpers import make_flight, make_offer, make_product, snapshot, store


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

    O menor preço de cada dia e o valor médio (o gráfico que abre) e, para o "Por loja", o
    preço de cada loja em cada dia, na mesma ordem das linhas do PC.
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

    assert item["chart_store"] == "Menor preço do dia"
    pc_lines = {s["key"]: s["values"] for s in pc["chart"]["series"]}
    assert [h["d"] for h in item["history"]] == [
        (today - timedelta(days=n)).date().isoformat() for n in (2, 1, 0)
    ]
    assert [h["best"] for h in item["history"]] == [str(v) for v in pc_lines["best"]]
    assert [h["avg"] for h in item["history"]] == [str(v) for v in pc_lines["avg"]]
    assert [h["best"] for h in item["history"]] == ["80.00", "80.00", "90.00"]
    stores = {s["key"]: s for s in pc["store_chart"]["series"]}
    assert (
        item["chart_stores"] == [stores["s1"]["name"], stores["s2"]["name"]] == ["Kabum", "Amazon"]
    )
    assert [h["s"] for h in item["history"]] == [
        ["100.00", "80.00"], ["90.00", "80.00"], ["90.00", "130.00"],
    ]  # fmt: skip


def test_history_lowest_comes_from_any_store_and_a_missing_store_has_no_point(session):
    """O menor preço do dia vem de qualquer loja; loja sem preço naquele dia fica sem ponto."""
    product = make_product(session)
    today = utcnow()
    old = make_offer(session, product, "amazon", price="120.00", checked_at=today - timedelta(3))
    make_offer(session, product, "kabum", price="100.00", checked_at=today)
    snapshot(session, old, "120.00", at=today - timedelta(days=3))

    history_ = mobile_snapshot.build(session)["products"][0]["history"]

    assert history_[0]["best"] == "120.00"  # a Kabum ainda não existia: vale a Amazon
    assert history_[0]["s"] == [None, "120.00"]  # Kabum (mais barata hoje) primeiro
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


def _quote(session, flight, price: str, days_ago: int, options: list[dict] | None = None) -> None:
    """Grava uma checagem do voo.

    Args:
        session: Sessão do banco.
        flight: Voo checado.
        price: Menor preço em texto.
        days_ago: Há quantos dias foi a checagem.
        options: Opções guardadas na checagem.
    """
    session.add(
        FlightQuote(flight_id=flight.id, price=Decimal(price), airline="TAP",
                    summary="TAP · direto", options=json.dumps(options or []),
                    captured_at=utcnow() - timedelta(days=days_ago))
    )  # fmt: skip
    session.commit()


def test_flights_go_to_the_phone_with_numbers_options_and_chart(session):
    """Os voos vão para o celular com os números, as opções de hoje e o gráfico do PC."""
    flight = make_flight(
        session, reference_price=Decimal("9000.00"), last_price=Decimal("8550.00"),
        typical_price_low=Decimal("7900"), typical_price_high=Decimal("9600"),
        alert_threshold_pct=Decimal("10"), nonstop=True, price_level="low",
        google_flights_url="https://www.google.com/travel/flights?tfs=X",
    )  # fmt: skip
    _quote(session, flight, "8800", 1)
    option = {"airline": "TAP", "numbers": "TP 82", "departure": "21:55", "price": "8550"}
    _quote(session, flight, "8550", 0, [option | {"departure_token": "TOKEN-TAP"}])
    option = option | {"sellers": []}  # checagem sem lojas

    item = mobile_snapshot.build(session)["flights"][0]

    assert item["id"] == flight.id
    assert item["title"] == "São Paulo ⇄ Lisboa"
    assert item["status"] == "monitoring"
    assert item["outbound"] == "2027-03-12"
    assert item["return_date"] == "2027-03-26"
    assert item["people"] == "2 adultos"
    assert item["nonstop"] is True
    assert item["route"] == "GRU, CGH → LIS"
    assert item["price"] == "8550.00"
    assert item["summary"] == "TAP · direto"
    assert item["deviation"] == "-5.0"
    assert item["reference"] == "9000.00"
    assert item["typical"] == ["7900", "9600"]
    assert item["threshold"] == "10"
    assert item["alert_price"] == "8100.00"
    assert item["level"] == "low"
    assert item["url"] == "https://www.google.com/travel/flights?tfs=X"
    assert item["options"] == [{**option, "deviation": "-5.0"}]  # sem o token da SerpApi
    assert [h["best"] for h in item["history"]] == ["8800", "8550"]
    assert all(h["avg"] for h in item["history"])


def test_flights_on_the_phone_follow_the_pc_order_without_the_trashed(session):
    """Os voos seguem a ordem do PC: monitorados, sem monitorar e encerrados; lixeira fora."""
    make_flight(session, destination_name="Encerrado", status=FlightStatus.ended)
    make_flight(session, destination_name="Pausado", status=FlightStatus.paused)
    make_flight(session, destination_name="Lixeira", status=FlightStatus.trashed)
    make_flight(session, destination_name="Monitorado")

    flights = mobile_snapshot.build(session)["flights"]

    assert [f["title"].split(" ")[-1] for f in flights] == ["Monitorado", "Pausado", "Encerrado"]


def test_flight_never_checked_goes_with_the_error_and_no_price(session):
    """Voo ainda sem preço vai sem preço e com o erro da última checagem."""
    make_flight(session, last_error="Nenhum voo com preço para essas datas.")

    item = mobile_snapshot.build(session)["flights"][0]

    assert item["price"] is None
    assert item["options"] == []
    assert item["history"] == []
    assert item["alert_price"] is None
    assert item["error"] == "Nenhum voo com preço para essas datas."


def test_stores_go_to_the_phone_by_name_with_the_block(session):
    """As lojas vão para o celular em ordem de nome, dizendo quais estão bloqueadas."""
    blocked = store(session, "kabum")
    blocked.enabled = False
    session.add(blocked)
    session.commit()

    stores = mobile_snapshot.build(session)["stores"]

    assert [s["name"] for s in stores] == sorted(s["name"] for s in stores)
    kabum = next(s for s in stores if s["id"] == blocked.id)
    assert kabum == {"id": blocked.id, "name": "Kabum", "domain": blocked.domain, "enabled": False}
    assert all(s["enabled"] for s in stores if s["id"] != blocked.id)


def test_trash_goes_to_the_phone_newest_first(session):
    """A lixeira vai para o celular, do mais recente para o mais antigo, com a data."""
    now = utcnow()
    old = make_product(
        session,
        title="Antigo",
        status=ProductStatus.trashed,
        trashed_at=now - timedelta(days=3),
        image_url="https://img/x.jpg",
    )
    make_product(session, title="Novo", status=ProductStatus.trashed, trashed_at=now)
    make_product(session, title="Na lista")
    flight = make_flight(session, status=FlightStatus.trashed, trashed_at=now)

    trash = mobile_snapshot.build(session)["trash"]

    assert [p["title"] for p in trash["products"]] == ["Novo", "Antigo"]
    assert trash["products"][1] == {
        "id": old.id,
        "title": "Antigo",
        "image": "https://img/x.jpg",
        "trashed_at": pytest.approx((now - timedelta(days=3)).timestamp()),
    }
    assert trash["flights"] == [
        {
            "id": flight.id,
            "title": "São Paulo ⇄ Lisboa",
            "trashed_at": pytest.approx(now.timestamp()),
        }
    ]
    assert trash["days"] == 30


def test_flight_goes_to_the_phone_with_todays_stores_and_their_history(session):
    """O voo leva as lojas de hoje (com a diferença para o valor médio) e o histórico delas."""
    flight = make_flight(session, reference_price=Decimal("25000.00"),
                         last_price=Decimal("21748.00"))  # fmt: skip
    sellers = [{"name": "maxmilhas", "price": "21748", "airline": False, "separate": False},
               {"name": "Azul", "price": "47772", "airline": True, "separate": False}]  # fmt: skip
    yesterday = [{"name": "maxmilhas", "price": "23000", "airline": False, "separate": False}]
    option = {"airline": "Azul", "numbers": "AD 2524", "price": "21748"}
    _quote(session, flight, "23000", 1, [option | {"sellers": yesterday, "departure_token": "T"}])
    _quote(
        session,
        flight,
        "21748",
        0,
        [option | {"sellers": sellers, "returning": {"numbers": "AD 2525"}}],
    )

    item = mobile_snapshot.build(session)["flights"][0]

    best = item["options"][0]
    assert [(s["name"], s["deviation"]) for s in best["sellers"]] == [
        ("maxmilhas", "-13.0"), ("Azul", "91.1"),
    ]  # fmt: skip
    assert best["returning"] == {"numbers": "AD 2525"}
    assert item["chart_stores"] == ["maxmilhas", "Azul"]
    assert [h["s"] for h in item["history"]] == [["23000", None], ["21748", "47772"]]


def test_snapshot_says_the_pc_version(session):
    """O celular recebe a versão do app do PC, para mostrar nos Ajustes."""
    from app import __version__

    assert mobile_snapshot.build(session)["pc_version"] == __version__
