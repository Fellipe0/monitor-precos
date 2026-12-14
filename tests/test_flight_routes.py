"""Telas da aba Voos: adicionar, lista, página do voo, checar agora, situação e lixeira."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import Flight, FlightQuote, FlightStatus, SerpApiKey, utcnow
from app.services import flights, products
from app.sources import serpapi_flights
from app.sources.serpapi_flights import Reading
from helpers import make_flight, make_product

OUTBOUND = (utcnow() + timedelta(days=90)).date()
RETURN = OUTBOUND + timedelta(days=14)


def reading(price: str = "7842") -> Reading:
    """Leitura do Google Voos de mentira, com uma opção direta da TAP.

    Args:
        price: Menor preço.

    Returns:
        A leitura.
    """
    option = {
        "airline": "TAP Air Portugal", "numbers": "TP 82", "departure": "21:55",
        "arrival": "11:10 (+1)", "route": "GRU → LIS", "duration": "9h15", "stops": 0,
        "summary": "TAP Air Portugal · direto", "price": price,
    }  # fmt: skip
    return Reading(
        price=Decimal(price), airline="TAP Air Portugal", summary=option["summary"],
        options=[option], typical=(Decimal("7900"), Decimal("9600")), price_level="low",
        google_url="https://www.google.com/travel/flights?tfs=X",
    )  # fmt: skip


@pytest.fixture
def google(session: Session, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Google Voos de mentira, com uma chave da SerpApi cadastrada.

    Args:
        session: Sessão do banco.
        monkeypatch: Fixture do pytest para trocar a busca.

    Returns:
        Lista dos voos checados.
    """
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    checked = []

    def fetch(s: Session, flight: Flight) -> Reading:
        """Anota o voo e devolve a leitura padrão.

        Args:
            s: Sessão do banco.
            flight: Voo checado.

        Returns:
            A leitura.
        """
        checked.append(flight.id)
        return reading()

    monkeypatch.setattr(serpapi_flights, "fetch", fetch)
    monkeypatch.setattr(flights.notifier, "notify", lambda *a, **k: None)
    return checked


def form(**fields: object) -> dict:
    """Formulário de um voo válido.

    Args:
        **fields: Campos que mudam o padrão.

    Returns:
        Os campos do formulário.
    """
    base = {
        "trip": "round", "origin": "São Paulo (GRU, CGH)", "destination": "Lisboa (LIS)",
        "outbound": OUTBOUND.isoformat(), "return_date": RETURN.isoformat(), "adults": "2",
        "children": "1", "infants": "0", "nonstop": "on",
    }  # fmt: skip
    return {**base, **fields}


def test_menu_has_flights_and_slots(client: TestClient, session: Session) -> None:
    """O menu tem a aba Voos, e as vagas contam produto = 1 e voo = 11."""
    make_product(session)
    make_flight(session)
    page = client.get("/").text
    assert 'href="/voos"' in page
    assert "12 de 23" in page
    assert "produto = 1 · voo = 11" in page


def test_flights_page_has_the_form_and_an_empty_list(client: TestClient) -> None:
    """A aba Voos abre com o formulário e a lista vazia."""
    page = client.get("/voos").text
    assert "Monitorar um voo" in page
    assert "Só voo direto" in page
    assert "Ocupa <strong>11 vagas</strong>" in page
    assert "Nenhum voo sendo monitorado" in page


def test_airport_suggestions_come_from_the_city_name(client: TestClient) -> None:
    """Digitar a cidade traz as sugestões de aeroporto."""
    page = client.get("/voos/aeroportos", params={"q": "lisboa"}).text
    assert '<option value="Lisboa (LIS)">' in page
    assert client.get("/voos/aeroportos", params={"q": ""}).text.strip() == ""
    by_field = client.get("/voos/aeroportos", params={"destination": "sao paulo"}).text
    assert "São Paulo (CGH, GRU)" in by_field


def test_add_flight_checks_it_and_opens_its_page(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """Salvar o voo já checa o preço e abre a página dele."""
    response = client.post("/voos", data=form(), headers={"HX-Request": "true"})
    flight = session.exec(select(Flight)).one()
    assert response.headers["HX-Redirect"] == f"/voos/{flight.id}?msg=flight_created"
    assert google == [flight.id]
    session.refresh(flight)
    assert flight.last_price == Decimal("7842")
    assert flight.nonstop and flight.children == 1


def test_one_way_ignores_the_return_date(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """Só ida não guarda a volta, mesmo com a data preenchida."""
    client.post("/voos", data=form(trip="oneway"), headers={"HX-Request": "true"})
    assert session.exec(select(Flight)).one().return_date is None


def test_unchecked_box_means_any_number_of_stops(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """Sem marcar "Só voo direto", aceita voo com parada."""
    data = form()
    del data["nonstop"]
    client.post("/voos", data=data, headers={"HX-Request": "true"})
    assert session.exec(select(Flight)).one().nonstop is False


def test_form_error_is_shown_without_saving(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """Erro do formulário aparece em português e nada é salvo."""
    response = client.post("/voos", data=form(destination="GRU"), headers={"HX-Request": "true"})
    assert "Origem e destino são o mesmo lugar" in response.text
    assert session.exec(select(Flight)).all() == []


def test_missing_date_is_an_error(client: TestClient, session: Session, google: list[int]) -> None:
    """Sem a data da ida, o formulário pede a data."""
    response = client.post("/voos", data=form(outbound=""), headers={"HX-Request": "true"})
    assert "Escolha a data da ida" in response.text
    response = client.post("/voos", data=form(return_date=""), headers={"HX-Request": "true"})
    assert "Escolha a data da volta" in response.text


def test_no_room_for_a_flight(client: TestClient, session: Session, google: list[int]) -> None:
    """Sem 11 vagas livres, o formulário explica e mostra o caminho."""
    for _ in range(products.max_monitoring(session) - 3):
        make_product(session)
    response = client.post("/voos", data=form(), headers={"HX-Request": "true"})
    assert "Não cabem as 11 vagas" in response.text
    assert session.exec(select(Flight)).all() == []


def test_list_shows_price_average_and_ended_flights(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """A lista mostra o menor preço, o valor médio e separa os encerrados."""
    flight = make_flight(session)
    flights.check(session, flight, notify=lambda *a: None)
    make_flight(session, origin="REC", origin_name="Recife", destination="FOR",
                destination_name="Fortaleza", status=FlightStatus.ended)  # fmt: skip
    page = client.get("/voos").text
    assert "São Paulo ⇄ Lisboa" in page
    assert "R$ 7.842,00" in page
    assert "TAP Air Portugal · direto" in page
    assert "Encerrados" in page
    assert "Recife ⇄ Fortaleza" in page


def test_flight_page_shows_numbers_options_chart_and_google_link(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """A página do voo tem os números, as opções de hoje, o gráfico e o link do Google Voos."""
    flight = make_flight(session)
    yesterday = utcnow() - timedelta(days=1)
    session.add(FlightQuote(flight_id=flight.id, price=Decimal("8800"), airline="LATAM",
                            summary="LATAM · direto", captured_at=yesterday))  # fmt: skip
    session.commit()
    flights.check(session, flight, notify=lambda *a: None)
    page = client.get(f"/voos/{flight.id}").text
    assert "São Paulo ⇄ Lisboa" in page
    assert "2 adultos" in page
    assert "Lojas de hoje" in page and "Voos de hoje" not in page
    assert "<th>Loja</th><th>Companhia</th>" in page
    assert "TP 82" in page and "21:55" in page
    assert "R$ 7.900,00–R$ 9.600,00" in page
    assert "Preço baixo" in page
    assert "tfs=X" in page
    assert "data-chart" in page
    assert "Menor preço do dia" in page


def test_flight_page_before_the_first_check(client: TestClient, session: Session) -> None:
    """Antes da 1ª checagem, a página diz que ainda não checou."""
    flight = make_flight(session, last_error="Nenhuma chave da SerpApi cadastrada")
    page = client.get(f"/voos/{flight.id}").text
    assert "Ainda sem preço" in page
    assert "Nenhuma chave da SerpApi cadastrada" in page


def test_unknown_flight_is_not_found(client: TestClient) -> None:
    """Voo que não existe responde 404."""
    assert client.get("/voos/999").status_code == 404


def test_check_now_spends_one_search(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """O botão Checar agora checa na hora e volta para a página."""
    flight = make_flight(session)
    response = client.post(f"/voos/{flight.id}/check", follow_redirects=False)
    assert response.headers["location"] == f"/voos/{flight.id}?msg=flight_checked"
    assert google == [flight.id]


def test_pause_purchase_and_monitor_again(
    client: TestClient, session: Session, google: list[int]
) -> None:
    """Pausar e comprar liberam as vagas; voltar a monitorar precisa delas."""
    flight = make_flight(session)
    client.post(f"/voos/{flight.id}/status", data={"status": "paused"})
    session.refresh(flight)
    assert flight.status == FlightStatus.paused
    for _ in range(products.max_monitoring(session) - 3):
        make_product(session)
    response = client.post(
        f"/voos/{flight.id}/status", data={"status": "monitoring"}, follow_redirects=False
    )
    assert response.headers["location"].endswith("msg=flight_full")
    assert "Não cabem as 11 vagas" in client.get(f"/voos/{flight.id}?msg=flight_full").text
    client.post(f"/voos/{flight.id}/status", data={"status": "purchased"})
    session.refresh(flight)
    assert flight.status == FlightStatus.purchased


def test_ended_flight_cannot_be_turned_back_on(client: TestClient, session: Session) -> None:
    """Voo encerrado não volta a ser monitorado."""
    flight = make_flight(session, outbound_date=date(2020, 1, 1), status=FlightStatus.ended)
    response = client.post(
        f"/voos/{flight.id}/status", data={"status": "monitoring"}, follow_redirects=False
    )
    assert response.headers["location"].endswith("msg=flight_past")
    session.refresh(flight)
    assert flight.status == FlightStatus.ended


def test_status_refuses_trash_and_ended(client: TestClient, session: Session) -> None:
    """Lixeira e encerrar não são escolhas do botão de situação."""
    flight = make_flight(session)
    assert client.post(f"/voos/{flight.id}/status", data={"status": "trashed"}).status_code == 400


def test_alert_threshold_can_change(client: TestClient, session: Session) -> None:
    """Dá para mudar o quanto abaixo do valor médio alerta."""
    flight = make_flight(session)
    client.post(f"/voos/{flight.id}/threshold", data={"pct": "10"})
    session.refresh(flight)
    assert flight.alert_threshold_pct == Decimal("10")


def test_trash_restore_and_delete(client: TestClient, session: Session) -> None:
    """Lixeira: aparece na Lixeira, volta pausado e pode ser apagado de vez."""
    flight = make_flight(session)
    client.post(f"/voos/{flight.id}/trash")
    session.refresh(flight)
    assert flight.status == FlightStatus.trashed
    trash = client.get("/trash").text
    assert "São Paulo ⇄ Lisboa" in trash
    assert "Apaga em" in trash
    client.post(f"/voos/{flight.id}/restore")
    session.refresh(flight)
    assert flight.status == FlightStatus.paused
    flight_id = flight.id
    client.post(f"/voos/{flight_id}/trash")
    client.post(f"/voos/{flight_id}/delete")
    session.expire_all()
    assert session.get(Flight, flight_id) is None


def test_trashed_flight_is_not_listed_on_flights_page(client: TestClient, session: Session) -> None:
    """Voo na lixeira sai da aba Voos."""
    make_flight(session, status=FlightStatus.trashed, trashed_at=utcnow())
    assert "São Paulo ⇄ Lisboa" not in client.get("/voos").text


def test_product_list_counts_the_flight_slots(client: TestClient, session: Session) -> None:
    """A lista de produtos mostra as vagas ocupadas também pelos voos."""
    make_flight(session)
    assert "11 de 23 vagas" in client.get("/").text
