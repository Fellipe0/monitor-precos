"""Testes das ações feitas no celular (pausar, lixeira, alerta, bloquear loja) e atendidas no PC."""

from datetime import date
from decimal import Decimal

import pytest
from sqlmodel import Session

from app.mobile import actions
from app.models import FlightStatus, ProductStatus
from helpers import make_flight, make_offer, make_product, store


def act(session: Session, **item: object) -> dict:
    """Atende uma ação do celular.

    Args:
        session: Sessão do banco.
        **item: Campos da ação ("target", "id", "do" e, no alerta, "pct").

    Returns:
        A resposta para o celular.
    """
    return actions.apply(session, {"kind": "action", **item})


@pytest.mark.parametrize(
    ("do", "status"),
    [("pause", ProductStatus.paused), ("purchased", ProductStatus.purchased)],
)
def test_product_paused_or_bought_from_the_phone(session, do, status):
    """Pausar ou marcar como comprado no celular muda o produto no PC."""
    product = make_product(session, title="Cooktop")

    answer = act(session, target="product", id=product.id, do=do)

    session.refresh(product)
    assert product.status == status
    assert answer["ok"] is True
    assert answer["title"] == "Cooktop"


def test_product_back_to_monitoring_without_room_is_refused(session, monkeypatch):
    """Voltar a monitorar sem vaga é recusado, com o mesmo recado do PC."""
    monkeypatch.setattr(actions.products, "has_room", lambda *a, **k: False)
    product = make_product(session, status=ProductStatus.paused)

    answer = act(session, target="product", id=product.id, do="monitor")

    session.refresh(product)
    assert product.status == ProductStatus.paused
    assert answer["ok"] is False
    assert "máximo" in answer["error"]


def test_product_trashed_and_restored_from_the_phone(session):
    """Lixeira e restaurar pelo celular; restaurado volta pausado, como no PC."""
    product = make_product(session)

    act(session, target="product", id=product.id, do="trash")
    session.refresh(product)
    assert product.status == ProductStatus.trashed
    assert product.trashed_at is not None

    act(session, target="product", id=product.id, do="restore")
    session.refresh(product)
    assert product.status == ProductStatus.paused
    assert product.trashed_at is None


def test_product_alert_threshold_from_the_phone(session):
    """O gatilho do alerta muda pelo celular; aceita vírgula."""
    product = make_product(session)

    answer = act(session, target="product", id=product.id, do="threshold", pct="7,5")

    session.refresh(product)
    assert product.alert_threshold_pct == Decimal("7.5")
    assert answer["ok"] is True


@pytest.mark.parametrize("pct", ["0", "90", "abc", None])
def test_product_alert_threshold_out_of_range_is_refused(session, pct):
    """Gatilho fora de 0 a 90% (ou que não é número) é recusado e nada muda."""
    product = make_product(session)
    before = product.alert_threshold_pct

    answer = act(session, target="product", id=product.id, do="threshold", pct=pct)

    session.refresh(product)
    assert product.alert_threshold_pct == before
    assert answer["ok"] is False


@pytest.mark.parametrize(
    ("do", "status"),
    [("pause", FlightStatus.paused), ("purchased", FlightStatus.purchased)],
)
def test_flight_paused_or_bought_from_the_phone(session, do, status):
    """Pausar ou marcar o voo como comprado no celular muda o voo no PC."""
    flight = make_flight(session)

    answer = act(session, target="flight", id=flight.id, do=do)

    session.refresh(flight)
    assert flight.status == status
    assert answer == {"ok": True, "title": "São Paulo ⇄ Lisboa"}


def test_flight_back_to_monitoring_after_the_date_is_refused(session):
    """Voo cuja ida já passou não volta a ser monitorado."""
    flight = make_flight(session, status=FlightStatus.paused, outbound_date=date(2020, 1, 1))

    answer = act(session, target="flight", id=flight.id, do="monitor")

    assert answer["ok"] is False
    assert "já passou" in answer["error"]


def test_flight_back_to_monitoring_without_room_is_refused(session, monkeypatch):
    """Voo sem as 11 vagas livres não volta a ser monitorado."""
    monkeypatch.setattr(actions.flights.products, "has_room", lambda *a, **k: False)
    flight = make_flight(session, status=FlightStatus.paused)

    answer = act(session, target="flight", id=flight.id, do="monitor")

    assert answer["ok"] is False
    assert "11 vagas" in answer["error"]


def test_flight_trashed_restored_and_alert_from_the_phone(session):
    """Voo vai para a lixeira, volta pausado e muda o gatilho do alerta pelo celular."""
    flight = make_flight(session)

    act(session, target="flight", id=flight.id, do="trash")
    session.refresh(flight)
    assert flight.status == FlightStatus.trashed

    act(session, target="flight", id=flight.id, do="restore")
    session.refresh(flight)
    assert flight.status == FlightStatus.paused

    act(session, target="flight", id=flight.id, do="threshold", pct="12")
    session.refresh(flight)
    assert flight.alert_threshold_pct == Decimal("12")


@pytest.mark.parametrize("pct", ["0.4", "89.5"])
def test_flight_alert_threshold_out_of_range_is_refused(session, pct):
    """Gatilho do voo fora de 0,5 a 89% é recusado."""
    flight = make_flight(session)

    assert act(session, target="flight", id=flight.id, do="threshold", pct=pct)["ok"] is False


def test_store_blocked_and_unblocked_from_the_phone_recomputes_the_average(session):
    """Bloquear a loja pelo celular tira ela do valor médio; desbloquear põe de volta."""
    product = make_product(session)
    make_offer(session, product, "kabum", price="100.00")
    make_offer(session, product, "amazon", price="200.00")
    kabum = store(session, "kabum")

    answer = act(session, target="store", id=kabum.id, do="block")

    session.refresh(kabum)
    session.refresh(product)
    assert kabum.enabled is False
    assert answer == {"ok": True, "title": "Kabum"}
    blocked_average = product.reference_price

    act(session, target="store", id=kabum.id, do="unblock")
    session.refresh(kabum)
    session.refresh(product)
    assert kabum.enabled is True
    assert product.reference_price != blocked_average


@pytest.mark.parametrize("target", ["product", "flight", "store"])
def test_action_on_something_the_pc_no_longer_has_is_refused(session, target):
    """Ação sobre algo que não existe mais no PC é recusada, sem erro."""
    answer = act(session, target=target, id=9999, do="block" if target == "store" else "pause")

    assert answer["ok"] is False
    assert "não existe mais" in answer["error"]


@pytest.mark.parametrize(
    "item",
    [
        {"target": "product", "id": "1", "do": "pause"},
        {"target": "product", "do": "pause"},
        {"target": "product", "id": 1, "do": "delete"},
        {"target": "store", "id": 1, "do": "trash"},
        {"target": "pc", "id": 1, "do": "pause"},
    ],
)
def test_unknown_action_is_left_for_a_newer_pc(session, item):
    """Ação que este PC não conhece (ou malformada) não apaga nem muda nada."""
    product = make_product(session)
    before = (product.status, product.alert_threshold_pct)

    answer = actions.apply(session, {"kind": "action", **item})

    session.refresh(product)
    assert (product.status, product.alert_threshold_pct) == before
    assert answer["ok"] is False
    assert answer["retry"] is True
