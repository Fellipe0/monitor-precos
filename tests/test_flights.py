"""Voos monitorados: cadastro, vagas, checagem diária, valor médio, alertas e lixeira."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, select

from app.models import Flight, FlightAlert, FlightQuote, FlightStatus, SerpApiKey
from app.services import flights, products
from app.services.products import LimitReachedError
from app.sources import maxmilhas, serpapi, serpapi_flights
from app.sources.serpapi import QuotaExceededError
from app.sources.serpapi_flights import Reading
from helpers import make_flight, make_product

TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 11, 0, tzinfo=UTC)


def form(**fields: object) -> dict:
    """Campos do formulário de um voo válido.

    Args:
        **fields: Campos que mudam o padrão.

    Returns:
        Os campos para flights.create.
    """
    base = {
        "origin": "São Paulo (GRU, CGH)", "destination": "Lisboa", "outbound": date(2027, 3, 12),
        "return_date": date(2027, 3, 26), "adults": 2, "children": 1, "infants": 0,
        "nonstop": True, "today": TODAY,
    }  # fmt: skip
    return {**base, **fields}


def reading(price: str | None = "7842", **fields: object) -> Reading:
    """Leitura do Google Voos de mentira.

    Args:
        price: Menor preço, ou None sem voos.
        **fields: Outros campos da leitura.

    Returns:
        A leitura.
    """
    if price is None:
        return Reading(**fields)
    option = {"airline": "TAP", "summary": "TAP · direto", "price": price}
    base = {
        "price": Decimal(price), "airline": "TAP", "summary": "TAP · direto", "options": [option],
        "typical": (Decimal("7900"), Decimal("9600")), "price_level": "typical",
        "google_url": "https://www.google.com/travel/flights?tfs=X",
    }  # fmt: skip
    return Reading(**{**base, **fields})


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> list[Reading | Exception]:
    """Google Voos de mentira: devolve as leituras da fila, uma por checagem.

    Args:
        monkeypatch: Fixture do pytest para trocar a busca.

    Returns:
        A fila de leituras (ou exceções), que o teste preenche.
    """
    queue = []

    def fetch(session: Session, flight: Flight) -> Reading:
        """Devolve a próxima leitura da fila.

        Args:
            session: Sessão do banco.
            flight: Voo checado.

        Returns:
            A leitura.

        Raises:
            Exception: Quando a fila tem uma exceção.
        """
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(serpapi_flights, "fetch", fetch)
    monkeypatch.setattr(maxmilhas, "add_to", lambda reading, flight: None)  # sem agência
    return queue


@pytest.fixture
def notified() -> list[tuple]:
    """Avisos mostrados no PC.

    Returns:
        Lista com os argumentos de cada aviso.
    """
    return []


def notify_into(notified: list[tuple]) -> Callable[..., None]:
    """Função de aviso que só anota.

    Args:
        notified: Lista onde anotar.

    Returns:
        A função.
    """
    return lambda *args: notified.append(args)


# ---------- Cadastro ----------


def test_create_saves_route_people_and_names(session: Session) -> None:
    """O cadastro guarda os códigos, os nomes das cidades e as pessoas."""
    flight = flights.create(session, **form())
    assert flight.origin == "GRU,CGH"
    assert flight.origin_name == "São Paulo"
    assert flight.destination == "LIS"
    assert flight.destination_name == "Lisboa"
    assert (flight.adults, flight.children, flight.infants) == (2, 1, 0)
    assert flight.nonstop is True
    assert flight.status == FlightStatus.monitoring


def test_one_way_has_no_return(session: Session) -> None:
    """Só ida fica sem data de volta."""
    assert flights.create(session, **form(return_date=None)).return_date is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"origin": "Cidade Inventada"}, "Não achei o aeroporto de origem"),
        ({"destination": ""}, "Não achei o aeroporto de destino"),
        ({"destination": "GRU"}, "Origem e destino são o mesmo lugar"),
        ({"outbound": date(2026, 12, 12)}, "A data da ida já passou"),
        ({"return_date": date(2027, 3, 11)}, "A volta é antes da ida"),
        ({"outbound": date(2027, 12, 1), "return_date": None}, "até 11 meses"),
        ({"adults": 0}, "pelo menos 1 adulto"),
        ({"infants": 3}, "Cada bebê de colo precisa de um adulto"),
        ({"adults": 8, "children": 2}, "No máximo 9 pessoas"),
    ],
)
def test_create_refuses_what_google_flights_cannot_search(
    session: Session, fields: dict, message: str
) -> None:
    """O cadastro recusa, com uma frase em português, o que não dá para buscar."""
    with pytest.raises(flights.FlightError, match=message):
        flights.create(session, **form(**fields))
    assert session.exec(select(Flight)).all() == []


def test_each_flight_takes_four_slots(session: Session) -> None:
    """Cada voo monitorado ocupa 11 vagas (3 buscas por dia), junto com os produtos."""
    make_product(session)
    flights.create(session, **form())
    assert products.used_slots(session) == 1 + flights.SLOTS_PER_FLIGHT == 12


def test_create_refuses_when_the_four_slots_do_not_fit(session: Session) -> None:
    """Sem 11 vagas livres o voo não entra."""
    for _ in range(products.max_monitoring(session) - 3):
        make_product(session)
    with pytest.raises(LimitReachedError):
        flights.create(session, **form())


def test_second_key_opens_room_for_flights(session: Session) -> None:
    """Mais uma chave da SerpApi abre mais vagas, também para voos."""
    for _ in range(products.MONITORING_PER_KEY - 3):
        make_product(session)
    session.add_all([SerpApiKey(key="chave-um-0000001"), SerpApiKey(key="chave-dois-000002")])
    session.commit()
    assert flights.create(session, **form()).id is not None


def test_products_cannot_take_the_slots_flights_use(session: Session) -> None:
    """Produto novo não entra quando os voos já ocupam as vagas."""
    for _ in range(products.max_monitoring(session) // flights.SLOTS_PER_FLIGHT):
        make_flight(session)
    left = products.max_monitoring(session) - products.used_slots(session)
    for _ in range(left):
        make_product(session)
    assert not products.has_room(session)


def test_paused_and_ended_flights_do_not_take_slots(session: Session) -> None:
    """Só voo monitorado ocupa vaga."""
    make_flight(session, status=FlightStatus.paused)
    make_flight(session, status=FlightStatus.ended)
    assert products.used_slots(session) == 0


# ---------- Checagem ----------


def test_check_saves_the_reading_and_the_google_range(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Checar guarda o menor preço, a faixa normal do Google, o nível e o link."""
    flight = make_flight(session)
    google.append(reading("7842", price_level="low"))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.last_price == Decimal("7842")
    assert flight.last_checked_at == NOW
    assert (flight.typical_price_low, flight.typical_price_high) == (
        Decimal("7900"),
        Decimal("9600"),
    )
    assert flight.price_level == "low"
    assert flight.google_flights_url.endswith("tfs=X")
    quote = session.exec(select(FlightQuote)).one()
    assert quote.price == Decimal("7842")
    assert quote.summary == "TAP · direto"
    assert json.loads(quote.options)[0]["airline"] == "TAP"


def test_reference_starts_at_the_middle_of_google_range(
    session: Session, google: list[Reading | Exception]
) -> None:
    """O valor médio começa no meio da faixa do Google e soma o preço de cada dia."""
    flight = make_flight(session)
    google.append(reading("7842"))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    # (8750 do Google + 7842 de hoje) / 2
    assert flight.reference_price == Decimal("8296.00")


def test_each_day_counts_once_in_the_reference(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Duas checagens no mesmo dia valem um dia só: o menor preço do dia."""
    flight = make_flight(session)
    google.extend([reading("9000"), reading("8000")])
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    flights.check(session, flight, notify=lambda *a: None, now=NOW + timedelta(hours=2))
    days = flights.daily_history(session, flight)
    assert [d.price for d in days] == [Decimal("8000")]
    assert flight.reference_price == Decimal("8375.00")  # (8750 + 8000) / 2


def test_reading_without_flights_keeps_the_last_price(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Dia sem voo com preço não apaga o último preço e diz o porquê."""
    flight = make_flight(session, last_price=Decimal("8000"))
    google.append(reading(None))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.last_price == Decimal("8000")
    assert flight.last_error == (
        "O Google Voos não mostrou voos nesta checagem (acontece às vezes); "
        "o preço guardado continua e o app tenta de novo na próxima."
    )
    assert flight.last_checked_at == NOW  # não tenta de novo antes de 1 dia


def test_check_adds_maxmilhas_to_what_google_brought(
    session: Session, google: list[Reading | Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checagem passa a leitura do Google pela MaxMilhas antes de guardar o preço."""
    flight = make_flight(session)
    google.append(reading("7842"))
    seen = []

    def add_to(found: Reading, checked: Flight) -> None:
        """MaxMilhas falsa: mais barata que o Google.

        Args:
            found: Leitura do Google.
            checked: Voo checado.
        """
        seen.append(checked.id)
        found.price, found.seller = Decimal("7500"), "MaxMilhas"
        found.options[0]["sellers"] = [{"name": "MaxMilhas", "price": "7500"}]

    monkeypatch.setattr(maxmilhas, "add_to", add_to)
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    quote = session.exec(select(FlightQuote)).one()
    assert seen == [flight.id] and flight.last_price == Decimal("7500")
    assert json.loads(quote.options)[0]["sellers"][0]["name"] == "MaxMilhas"


def test_google_empty_but_maxmilhas_with_the_flight_saves_the_price(
    session: Session, google: list[Reading | Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google vazio e a MaxMilhas com o voo: o preço fica guardado, sem aviso nem nova tentativa."""
    flight = make_flight(session)
    google.append(reading(None))

    def add_to(found: Reading, checked: Flight) -> None:
        """MaxMilhas falsa que acha o voo.

        Args:
            found: Leitura vazia do Google.
            checked: Voo checado.
        """
        option = {"airline": "Azul", "summary": "Azul · direto", "price": "23954.88"}
        found.price, found.airline, found.options = Decimal("23954.88"), "Azul", [option]
        found.summary = "Azul · direto · MaxMilhas"

    monkeypatch.setattr(maxmilhas, "add_to", add_to)
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.last_price == Decimal("23954.88") and flight.last_error is None
    assert flight.retry_at is None


def test_check_corrects_the_counter_with_the_real_use_of_the_account(
    session: Session, google: list[Reading | Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Depois da checagem, o contador vira o uso real da conta: busca do cache não gasta."""
    session.add(SerpApiKey(key="chave-um-0000001"))
    session.commit()
    monkeypatch.setattr(serpapi, "account_usage", lambda key: 121)
    flight = make_flight(session)
    google.append(reading(None))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert serpapi.usage_this_month(session) == 121


def test_quota_or_missing_key_does_not_break_the_check(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Sem cota ou sem chave, o voo fica com o aviso e tenta na próxima vez."""
    flight = make_flight(session)
    google.append(QuotaExceededError("Cota da SerpApi atingida (240/240 no mês)."))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert "Cota da SerpApi" in flight.last_error
    assert flight.last_checked_at is None


def test_unexpected_error_stays_on_the_flight(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Erro da SerpApi fica no voo, sem derrubar a checagem dos outros."""
    flight = make_flight(session)
    google.append(RuntimeError("HTTP 500"))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.last_error == "HTTP 500"
    assert flight.last_checked_at == NOW


def test_due_takes_flights_not_checked_in_the_last_day(session: Session) -> None:
    """A checagem é diária: só entra voo checado há 1 dia ou mais (ou nunca)."""
    never = make_flight(session)
    yesterday = make_flight(session, last_checked_at=NOW - timedelta(hours=24))
    make_flight(session, last_checked_at=NOW - timedelta(hours=23))
    make_flight(session, status=FlightStatus.paused)
    assert {f.id for f in flights.due(session, NOW)} == {never.id, yesterday.id}


def test_flight_ends_when_its_outbound_date_passes(session: Session) -> None:
    """No dia seguinte ao da ida, o voo é encerrado e para de gastar busca."""
    gone = make_flight(session, outbound_date=date(2026, 12, 12))
    today = make_flight(session, outbound_date=TODAY)
    assert flights.end_past(session, TODAY) == 1
    assert gone.status == FlightStatus.ended
    assert today.status == FlightStatus.monitoring


def test_check_due_checks_every_due_flight(
    session: Session,
    engine: Engine,
    google: list[Reading | Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tarefa do agendador encerra os vencidos e checa os que estão na hora."""
    make_flight(session)
    make_flight(session, outbound_date=date(2026, 12, 1))
    google.append(reading("7842"))
    monkeypatch.setattr(flights, "utcnow", lambda: NOW)
    assert flights.check_due(notify=lambda *a: None) == 1
    statuses = {f.status for f in session.exec(select(Flight)).all()}
    assert statuses == {FlightStatus.monitoring, FlightStatus.ended}


# ---------- Alertas ----------


def seed_days(session: Session, flight: Flight, prices: list[str]) -> None:
    """Grava checagens antigas, uma por dia, terminando ontem.

    Args:
        session: Sessão do banco.
        flight: Voo.
        prices: Preços, do mais antigo ao mais novo.
    """
    for back, price in enumerate(reversed(prices), start=1):
        session.add(
            FlightQuote(flight_id=flight.id, price=Decimal(price), airline="TAP",
                        summary="TAP · direto", captured_at=NOW - timedelta(days=back))
        )  # fmt: skip
    session.commit()
    flights.update_reference(session, flight)


def test_alert_when_price_falls_below_the_average(
    session: Session, google: list[Reading | Exception], notified: list[tuple]
) -> None:
    """Preço 5% (o padrão) abaixo do valor médio dispara o alerta no PC."""
    flight = make_flight(session)
    seed_days(session, flight, ["8750", "8750"])
    google.append(reading("8000"))
    assert flights.check(session, flight, notify=notify_into(notified), now=NOW) == 1
    alert = session.exec(select(FlightAlert)).one()
    assert (alert.price, alert.reference_price) == (Decimal("8000"), Decimal("8750.00"))
    title, where, price, reference, pct, url = notified[0]
    assert title == "São Paulo ⇄ Lisboa"
    assert where == "TAP · direto"
    assert pct == Decimal("8.6")
    assert url.endswith("tfs=X")


def test_no_alert_above_the_trigger(
    session: Session, google: list[Reading | Exception], notified: list[tuple]
) -> None:
    """Preço só um pouco abaixo da média não alerta."""
    flight = make_flight(session)
    seed_days(session, flight, ["8750"])
    google.append(reading("8500"))
    assert flights.check(session, flight, notify=notify_into(notified), now=NOW) == 0
    assert notified == []


def test_same_low_price_alerts_again_only_the_next_day(
    session: Session, google: list[Reading | Exception], notified: list[tuple]
) -> None:
    """O mesmo preço baixo só alerta de novo depois de 1 dia; se cair mais, alerta logo."""
    flight = make_flight(session)
    seed_days(session, flight, ["8750", "8750", "8750"])
    google.extend([reading("8000"), reading("8000"), reading("7900")])
    flights.check(session, flight, notify=notify_into(notified), now=NOW)
    flights.check(session, flight, notify=notify_into(notified), now=NOW + timedelta(hours=3))
    flights.check(session, flight, notify=notify_into(notified), now=NOW + timedelta(hours=4))
    assert [a[2] for a in notified] == [Decimal("8000"), Decimal("7900")]


def test_alert_also_goes_to_the_phones(
    session: Session, google: list[Reading | Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    """O alerta do voo também vai para os celulares e, tocado, abre a página do voo."""
    sent = []
    monkeypatch.setattr(
        flights.alerts,
        "notify_phones",
        lambda s, title, body, product_id, url, flight_id: sent.append(
            (title, body, product_id, url, flight_id)
        ),
    )
    flight = make_flight(session)
    seed_days(session, flight, ["8750"])
    google.append(reading("8000"))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    title, body, product_id, url, flight_id = sent[0]
    assert title == "✈️ São Paulo ⇄ Lisboa"
    assert "R$ 8.000,00" in body
    assert product_id is None
    assert flight_id == flight.id


def test_failing_notification_keeps_the_alert(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Aviso que falha não impede o registro do alerta."""

    def broken(*args: object) -> None:
        """Aviso que sempre falha.

        Args:
            *args: Ignorados.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("sem notificação")

    flight = make_flight(session)
    seed_days(session, flight, ["8750"])
    google.append(reading("8000"))
    assert flights.check(session, flight, notify=broken, now=NOW) == 1


def test_paused_flight_never_alerts(
    session: Session, google: list[Reading | Exception], notified: list[tuple]
) -> None:
    """Voo fora do monitoramento não alerta."""
    flight = make_flight(session, status=FlightStatus.paused)
    seed_days(session, flight, ["8750"])
    google.append(reading("7000"))
    assert flights.check(session, flight, notify=notify_into(notified), now=NOW) == 0


# ---------- Situação e lixeira ----------


def test_monitoring_again_needs_four_free_slots(session: Session) -> None:
    """Voltar a monitorar precisa de 11 vagas livres."""
    flight = make_flight(session, status=FlightStatus.paused)
    for _ in range(products.max_monitoring(session) - 3):
        make_product(session)
    with pytest.raises(LimitReachedError):
        flights.set_status(session, flight, FlightStatus.monitoring, today=TODAY)


def test_ended_flight_cannot_be_monitored_again(session: Session) -> None:
    """Voo cuja ida já passou não volta a ser monitorado."""
    flight = make_flight(session, outbound_date=date(2026, 12, 1), status=FlightStatus.ended)
    with pytest.raises(flights.FlightError, match="A data da ida já passou"):
        flights.set_status(session, flight, FlightStatus.monitoring, today=TODAY)


def test_purchased_flight_stops_monitoring(session: Session) -> None:
    """Marcar como comprado tira do monitoramento e libera as vagas."""
    flight = make_flight(session)
    flights.set_status(session, flight, FlightStatus.purchased, today=TODAY)
    assert flight.purchased_at is not None
    assert products.used_slots(session) == 0


def test_trash_restore_and_purge(session: Session) -> None:
    """Lixeira: sai do monitoramento, volta pausado e é apagado com o histórico."""
    flight = make_flight(session)
    session.add(FlightQuote(flight_id=flight.id, price=Decimal("1"), airline="A", summary="A"))
    session.add(FlightAlert(flight_id=flight.id, price=Decimal("1"), reference_price=Decimal("2"),
                            summary="A"))  # fmt: skip
    session.commit()
    flights.trash(session, flight)
    assert flight.status == FlightStatus.trashed
    assert products.used_slots(session) == 0
    flights.restore(session, flight)
    assert flight.status == FlightStatus.paused
    flights.trash(session, flight)
    flight.trashed_at = NOW - timedelta(days=31)
    session.commit()
    assert flights.purge_expired(session, now=NOW) == 1
    assert session.exec(select(Flight)).all() == []
    assert session.exec(select(FlightQuote)).all() == []
    assert session.exec(select(FlightAlert)).all() == []


def test_title_uses_the_round_trip_arrow() -> None:
    """Ida e volta usa ⇄; só ida, →."""
    round_trip = Flight(origin="GRU", origin_name="São Paulo", destination="LIS",
                        destination_name="Lisboa", outbound_date=TODAY,
                        return_date=TODAY)  # fmt: skip
    one_way = Flight(origin="GIG", origin_name="Rio de Janeiro", destination="SSA",
                     destination_name="Salvador", outbound_date=TODAY)  # fmt: skip
    assert flights.title(round_trip) == "São Paulo ⇄ Lisboa"
    assert flights.title(one_way) == "Rio de Janeiro → Salvador"


def test_people_text() -> None:
    """As pessoas em português, no singular e no plural."""
    assert flights.people(Flight(origin="A", origin_name="A", destination="B", destination_name="B",
                                 outbound_date=TODAY, adults=1)) == "1 adulto"  # fmt: skip
    many = Flight(origin="A", origin_name="A", destination="B", destination_name="B",
                  outbound_date=TODAY, adults=2, children=1, infants=2)  # fmt: skip
    assert flights.people(many) == "2 adultos, 1 criança, 2 bebês"


def phone(**fields: object) -> dict:
    """Voo como vem da fila do celular: texto, datas AAAA-MM-DD.

    Args:
        **fields: Campos que mudam o padrão.

    Returns:
        Os campos do item da fila.
    """
    base = {
        "kind": "flight", "origin": "São Paulo (GRU, CGH)", "destination": "Lisboa",
        "outbound": "2027-03-12", "return_date": "2027-03-26", "adults": 2, "children": 0,
        "infants": 0, "nonstop": True,
    }  # fmt: skip
    return {**base, **fields}


def test_flight_from_the_phone_is_saved_like_the_form(session: Session) -> None:
    """Voo cadastrado no celular entra como o do formulário do PC."""
    answer = flights.add_from_phone(session, phone(), today=TODAY)

    flight = session.get(Flight, answer["id"])
    assert answer["ok"] is True and answer["already"] is False
    assert answer["title"] == "São Paulo ⇄ Lisboa"
    assert (flight.origin, flight.destination, flight.adults, flight.nonstop) == (
        "GRU,CGH", "LIS", 2, True,
    )  # fmt: skip


def test_same_flight_from_the_phone_twice_is_kept_once(session: Session) -> None:
    """O mesmo voo mandado duas vezes do celular não vira dois."""
    first = flights.add_from_phone(session, phone(), today=TODAY)

    again = flights.add_from_phone(session, phone(destination="LIS"), today=TODAY)

    assert again == {**first, "already": True}
    assert len(session.exec(select(Flight)).all()) == 1


def test_one_way_flight_from_the_phone_has_no_return(session: Session) -> None:
    """Voo só de ida vindo do celular fica sem volta."""
    answer = flights.add_from_phone(session, phone(return_date=None), today=TODAY)

    assert session.get(Flight, answer["id"]).return_date is None
    assert answer["title"] == "São Paulo → Lisboa"


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"outbound": ""}, "Escolha a data da ida."),
        ({"return_date": "31/02"}, "Escolha a data da volta."),
        ({"outbound": "2026-01-01"}, "A data da ida já passou."),
        ({"destination": "Lugar Nenhum"}, "Não achei o aeroporto de destino"),
        ({"adults": "dois"}, "Número de pessoas inválido."),
    ],
)
def test_flight_from_the_phone_that_cannot_be_searched_answers_why(
    session: Session, fields: dict, error: str
) -> None:
    """Voo do celular que não dá para buscar volta com o motivo, sem salvar nada."""
    answer = flights.add_from_phone(session, phone(**fields), today=TODAY)

    assert answer["ok"] is False and answer["error"].startswith(error)
    assert session.exec(select(Flight)).all() == []


def test_flight_from_the_phone_without_room_answers_the_list_is_full(session: Session) -> None:
    """Sem as 11 vagas, o voo do celular volta com o aviso da lista cheia."""
    for _ in range(products.max_monitoring(session) - 3):
        make_product(session)

    answer = flights.add_from_phone(session, phone(), today=TODAY)

    assert answer["ok"] is False and "vagas" in answer["error"]


def test_empty_search_tries_again_once_two_hours_later(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Busca vazia agenda nova tentativa em 2 h (fora do cache de 1 h da SerpApi), uma vez só."""
    flight = make_flight(session, last_checked_at=NOW - timedelta(days=2))
    google.extend([reading(None), reading(None)])
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.retry_at == NOW + flights.RETRY_EMPTY_AFTER
    assert flight not in flights.due(session, NOW + timedelta(hours=1))
    assert flight in flights.due(session, NOW + flights.RETRY_EMPTY_AFTER)
    flights.check(session, flight, notify=lambda *a: None, now=NOW + flights.RETRY_EMPTY_AFTER)
    assert flight.retry_at is None  # vazia de novo: só amanhã, para não gastar à toa
    assert flight not in flights.due(session, NOW + timedelta(hours=5))


def test_search_with_price_clears_the_retry(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Quando a nova tentativa traz preço, ela some e o voo volta ao ritmo de 1 vez por dia."""
    flight = make_flight(session)
    google.extend([reading(None), reading("8000")])
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    flights.check(session, flight, notify=lambda *a: None, now=NOW + flights.RETRY_EMPTY_AFTER)
    assert flight.retry_at is None
    assert flight.last_price == Decimal("8000")


def test_empty_search_after_another_empty_day_tries_again(
    session: Session, google: list[Reading | Exception]
) -> None:
    """Num dia novo, a primeira busca vazia ganha de novo a sua tentativa extra."""
    flight = make_flight(
        session, last_error=flights.NO_FLIGHTS, last_checked_at=NOW - timedelta(days=1)
    )
    google.append(reading(None))
    flights.check(session, flight, notify=lambda *a: None, now=NOW)
    assert flight.retry_at == NOW + flights.RETRY_EMPTY_AFTER
