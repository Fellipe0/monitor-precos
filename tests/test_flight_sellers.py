"""Quem vende o voo: na checagem, as lojas do voo mais barato vêm junto e ficam guardadas."""

import json
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.models import Flight, FlightQuote, SerpApiKey, utcnow
from app.services import flights
from app.sources import serpapi, serpapi_flights
from helpers import make_flight


def leg(departure: str, arrival: str, number: str, start: str, end: str) -> dict:
    """Um trecho no formato da SerpApi.

    Args:
        departure: Aeroporto de saída.
        arrival: Aeroporto de chegada.
        number: Número do voo.
        start: Saída ("2027-10-28 05:15").
        end: Chegada.

    Returns:
        O trecho.
    """
    return {
        "departure_airport": {"id": departure, "time": start},
        "arrival_airport": {"id": arrival, "time": end},
        "duration": 150, "airline": "Azul", "flight_number": number,
    }  # fmt: skip


RETURNS = {
    "other_flights": [
        {"flights": [leg("MCZ", "GYN", "AD 2525", "2027-11-02 08:25", "2027-11-02 11:00")],
         "price": 21748, "booking_token": "RESERVA-MANHA"},
        {"flights": [leg("MCZ", "GYN", "AD 2527", "2027-11-02 18:00", "2027-11-02 20:35")],
         "price": 30100, "booking_token": "RESERVA-NOITE"},
    ],
}  # fmt: skip

BOOKING = {
    "booking_options": [
        {"together": {"book_with": "Azul", "airline": True, "price": 47772}},
        {"together": {"book_with": "maxmilhas", "price": 21748}},
        {"together": {"book_with": "Decolar", "price": 41613}},
        {"together": {"book_with": "123Milhas", "price": 25578}},
        {"separate_tickets": True,
         "departing": {"book_with": "Gotogate", "price": 12000},
         "returning": {"book_with": "Gotogate", "price": 11000}},
        {"together": {"book_with": "Sem preço"}},
    ],
}  # fmt: skip


def outbound(**tokens: str) -> dict:
    """Opção de ida como o app guarda, com os tokens da SerpApi.

    Args:
        **tokens: departure_token e/ou booking_token.

    Returns:
        A opção.
    """
    return {
        "airline": "Azul", "numbers": "AD 2524", "departure": "05:15", "arrival": "07:45",
        "route": "GYN → MCZ", "duration": "2h30", "stops": 0, "summary": "Azul · direto",
        "price": "21748",
    } | tokens  # fmt: skip


@pytest.fixture
def api(session: Session, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """SerpApi simulada: a busca com departure_token traz as voltas; a com booking_token, as lojas.

    Args:
        session: Sessão do banco.
        monkeypatch: Fixture do pytest para trocar o cliente HTTP.

    Returns:
        Lista com os parâmetros de cada busca feita.
    """
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Responde conforme o token.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        params = dict(request.url.params)
        calls.append(params)
        return httpx.Response(200, json=BOOKING if "booking_token" in params else RETURNS)

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


def trip(**fields: object) -> Flight:
    """Goiânia ⇄ Maceió, 8 adultos, só direto (não salvo).

    Args:
        **fields: Campos que mudam o padrão.

    Returns:
        O voo.
    """
    base = {
        "origin": "GYN", "origin_name": "Goiânia", "destination": "MCZ",
        "destination_name": "Maceió", "outbound_date": date(2027, 10, 28),
        "return_date": date(2027, 11, 2), "adults": 8, "nonstop": True,
    }  # fmt: skip
    return Flight(**{**base, **fields})


OUTBOUNDS = {
    "best_flights": [
        {"flights": [leg("GYN", "MCZ", "AD 2524", "2027-10-28 05:15", "2027-10-28 07:45")],
         "price": 47772, "departure_token": "IDA-1"},
    ],
    "other_flights": [
        {"flights": [leg("GYN", "MCZ", "AD 2526", "2027-10-28 12:00", "2027-10-28 14:30")],
         "price": 52000, "departure_token": "IDA-2"},
    ],
}  # fmt: skip


@pytest.fixture
def full_api(session: Session, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """SerpApi simulada para a checagem inteira: a lista de idas, as voltas e as lojas.

    Args:
        session: Sessão do banco.
        monkeypatch: Fixture do pytest para trocar o cliente HTTP.

    Returns:
        Lista com os parâmetros de cada busca feita.
    """
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Responde conforme o token: sem token, a lista de idas.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        params = dict(request.url.params)
        calls.append(params)
        if "booking_token" in params:
            return httpx.Response(200, json=BOOKING)
        if "departure_token" in params:
            return httpx.Response(200, json=RETURNS)
        return httpx.Response(200, json=OUTBOUNDS)

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


def test_option_keeps_the_tokens_to_ask_who_sells_it() -> None:
    """A leitura guarda o token de cada voo, o caminho para as lojas."""
    data = {"other_flights": [
        {"flights": [leg("GYN", "MCZ", "AD 2524", "2027-10-28 05:15", "2027-10-28 07:45")],
         "price": 21748, "departure_token": "IDA-1"},
        {"flights": [leg("GYN", "MCZ", "AD 2526", "2027-10-28 12:00", "2027-10-28 14:30")],
         "price": 25000, "booking_token": "RESERVA-2"},
    ]}  # fmt: skip
    options = serpapi_flights.parse(data).options
    assert options[0]["departure_token"] == "IDA-1"
    assert "booking_token" not in options[0]
    assert options[1]["booking_token"] == "RESERVA-2"


def test_round_trip_check_brings_every_store_of_the_cheapest_flight(
    session: Session, full_api: list[dict]
) -> None:
    """Ida e volta: 3 buscas (idas, volta mais barata, lojas); o preço é o da loja mais barata."""
    reading = serpapi_flights.fetch(session, trip())

    assert len(full_api) == 3
    assert "departure_token" not in full_api[0] and "booking_token" not in full_api[0]
    assert full_api[1]["departure_token"] == "IDA-1"
    assert full_api[2]["booking_token"] == "RESERVA-MANHA"
    assert serpapi.usage_this_month(session) == 3
    best = reading.options[0]
    assert [(s["name"], s["price"]) for s in best["sellers"]] == [
        ("maxmilhas", "21748"), ("Gotogate", "23000"), ("123Milhas", "25578"),
        ("Decolar", "41613"), ("Azul", "47772"),
    ]  # fmt: skip
    assert best["sellers"][-1]["airline"] is True
    assert best["sellers"][1]["separate"] is True
    assert best["returning"]["numbers"] == "AD 2525"
    assert best["returning"]["departure"] == "08:25"
    assert best["price"] == "21748"
    assert reading.price == Decimal("21748")
    assert reading.seller == "maxmilhas"
    assert reading.summary == "Azul · direto · maxmilhas"
    assert "sellers" not in reading.options[1]


def test_one_way_check_spends_two_searches(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Só ida já vem com o token das lojas: a lista e as lojas, 2 buscas."""
    one_way = {k: v for k, v in OUTBOUNDS["best_flights"][0].items() if k != "departure_token"}
    monkeypatch.setitem(OUTBOUNDS, "best_flights", [one_way | {"booking_token": "RESERVA-IDA"}])
    reading = serpapi_flights.fetch(session, trip(return_date=None))
    assert len(full_api) == 2
    assert full_api[1]["booking_token"] == "RESERVA-IDA"
    assert reading.options[0]["returning"] is None
    assert reading.seller == "maxmilhas"


def test_separate_tickets_from_two_stores_show_both_names(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ida e volta compradas em lojas diferentes aparecem com os dois nomes e o preço somado."""
    extra = {"separate_tickets": True,
             "departing": {"book_with": "Azul", "price": 9000},
             "returning": {"book_with": "Gol", "price": 9500}}  # fmt: skip
    monkeypatch.setitem(BOOKING, "booking_options", BOOKING["booking_options"] + [extra])
    first = serpapi_flights.fetch(session, trip()).options[0]["sellers"][0]
    assert (first["name"], first["price"]) == ("Azul + Gol", "18500")


def test_stores_failing_keep_the_price_of_the_list(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se a busca das lojas falhar (rede, cota), a checagem fica com o preço da lista."""

    def boom(*args: object) -> None:
        """Simula a falha das lojas.

        Args:
            *args: Ignorados.

        Raises:
            serpapi.QuotaExceededError: Sempre.
        """
        raise serpapi.QuotaExceededError

    monkeypatch.setattr(serpapi_flights, "_sellers", boom)
    reading = serpapi_flights.fetch(session, trip())
    assert reading.price == Decimal("47772")
    assert reading.seller == ""
    assert reading.summary == "Azul · direto"
    assert "sellers" not in reading.options[0]


def test_round_trip_without_returns_has_no_stores(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem volta no Google do Brasil nem no dos EUA: sem lojas, e a busca delas não é feita."""
    monkeypatch.setitem(RETURNS, "other_flights", [])
    reading = serpapi_flights.fetch(session, trip())
    assert [c.get("gl") for c in full_api] == ["br", "br", "us"]
    assert "booking_token" not in full_api[-1]
    assert reading.options[0]["sellers"] == []
    assert reading.price == Decimal("47772")


def test_flight_without_token_spends_only_the_list(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Voo sem token na resposta fica só com a lista (1 busca)."""
    monkeypatch.setitem(
        OUTBOUNDS, "best_flights", [{k: v for k, v in OUTBOUNDS["best_flights"][0].items()
                                     if k != "departure_token"}]
    )  # fmt: skip
    reading = serpapi_flights.fetch(session, trip())
    assert len(full_api) == 1
    assert "sellers" not in reading.options[0]


def test_tokens_stay_off_the_phone() -> None:
    """Os tokens da SerpApi não vão para o celular; as lojas vão."""
    option = outbound(departure_token="IDA-1") | {"sellers": [{"name": "maxmilhas"}]}
    shown = serpapi_flights.public(option)
    assert "departure_token" not in shown
    assert shown["sellers"] == [{"name": "maxmilhas"}]


def saved(session: Session, **extra: object) -> Flight:
    """Voo Goiânia ⇄ Maceió salvo, com uma checagem cuja opção mais barata tem as lojas.

    Args:
        session: Sessão do banco.
        **extra: Campos a mais na opção mais barata.

    Returns:
        O voo.
    """
    flight = make_flight(
        session, origin="GYN", origin_name="Goiânia", destination="MCZ",
        destination_name="Maceió", adults=8, last_price=Decimal("21748"),
    )  # fmt: skip
    session.add(
        FlightQuote(flight_id=flight.id, price=Decimal("21748"), airline="Azul",
                    summary="Azul · direto · maxmilhas",
                    options=json.dumps([outbound(**extra), outbound() | {"numbers": "AD 2526"}]),
                    captured_at=utcnow())
    )  # fmt: skip
    session.commit()
    return flight


SELLERS = [
    {"name": "maxmilhas", "price": "21748", "airline": False, "separate": False},
    {"name": "Gotogate", "price": "23000", "airline": False, "separate": True},
    {"name": "Azul", "price": "47772", "airline": True, "separate": False},
]  # fmt: skip


def test_flight_page_shows_the_stores_instead_of_the_flights(
    client: TestClient, session: Session
) -> None:
    """A página do voo mostra as lojas que vendem o voo no lugar de "Voos de hoje", já abertas."""
    returning = {"numbers": "AD 2525", "departure": "08:25", "arrival": "11:00"}
    flight = saved(session, sellers=SELLERS, returning=returning)
    flight.reference_price = Decimal("23000")
    session.add(flight)
    session.commit()
    page = client.get(f"/voos/{flight.id}").text
    assert "Lojas de hoje" in page
    assert "Voos de hoje" not in page
    assert "<th>Loja</th><th>Companhia</th>" in page  # quem vende e a companhia do voo
    assert page.count('data-label="Companhia">Azul<') == len(SELLERS)
    assert "<details" not in page
    assert page.index("maxmilhas") < page.index("Gotogate") < page.index("companhia aérea")
    assert "R$ 21.748,00" in page and "R$ 47.772,00" in page
    assert "ida e volta separadas" in page
    assert "AD 2524" in page and "05:15 → 07:45" in page  # o voo das lojas
    assert "AD 2525" in page and "08:25 → 11:00" in page  # a volta usada
    assert "AD 2526" not in page  # os outros voos saem da página
    assert "−5,4%" in page or "-5,4%" in page  # diferença de cada loja para o valor médio
    assert serpapi.usage_this_month(session) == 0


def test_store_read_directly_links_to_its_own_search(client: TestClient, session: Session) -> None:
    """Loja lida direto no site dela (MaxMilhas) abre a busca de lá; as do Google não têm link."""
    url = "https://www.maxmilhas.com.br/busca-passagens-aereas/RT/GYN/MCZ/2027-03-12/2027-03-26/8/0/0/EC"
    direct = {"name": "MaxMilhas", "price": "21700", "airline": False, "separate": False,
              "url": url}  # fmt: skip
    flight = saved(session, sellers=[direct, *SELLERS[1:]])
    page = client.get(f"/voos/{flight.id}").text
    assert f'<a href="{url}" target="_blank" rel="noopener noreferrer">MaxMilhas ↗</a>' in page
    assert page.count('rel="noopener noreferrer">') == page.count("↗")
    assert "Lojas do Google Voos e da MaxMilhas" in page


def test_flight_page_without_stores_lists_the_airline_as_the_store(
    client: TestClient, session: Session
) -> None:
    """Sem a lista de lojas, cada voo aparece em "Lojas de hoje" vendido pela própria companhia."""
    flight = saved(session)
    page = client.get(f"/voos/{flight.id}").text
    assert "Lojas de hoje" in page
    assert "Voos de hoje" not in page
    assert "<th>Loja</th><th>Companhia</th>" in page
    assert '<td class="cell-head"><strong>Azul</strong>' in page  # a loja é a própria Azul
    assert "AD 2524" in page


def test_flight_page_says_when_google_showed_no_stores(
    client: TestClient, session: Session
) -> None:
    """Checagem que buscou as lojas e não veio nenhuma avisa na tela, em vez de só sumir."""
    flight = saved(session, sellers=[], returning=None)
    page = client.get(f"/voos/{flight.id}").text
    assert "Lojas de hoje" in page
    assert "O Google Voos não mostrou lojas para este voo" in page


def test_flight_page_before_stores_existed_has_no_warning(
    client: TestClient, session: Session
) -> None:
    """Checagem de antes das lojas não ganha o aviso: ela nem chegou a buscar."""
    flight = saved(session)
    assert "não mostrou lojas" not in client.get(f"/voos/{flight.id}").text


def test_check_now_says_how_many_searches_it_spends(client: TestClient, session: Session) -> None:
    """O "Checar agora" avisa o custo: até 3 buscas em ida e volta, até 2 só ida."""
    flight = saved(session)
    assert "Gasta até 3 buscas da SerpApi" in client.get(f"/voos/{flight.id}").text
    flight.return_date = None
    session.add(flight)
    session.commit()
    assert "Gasta até 2 buscas da SerpApi" in client.get(f"/voos/{flight.id}").text


def quote_on(session: Session, flight: Flight, days_ago: int, sellers: list[tuple]) -> None:
    """Grava uma checagem antiga do voo com as lojas daquele dia.

    Args:
        session: Sessão do banco.
        flight: Voo.
        days_ago: Há quantos dias.
        sellers: (loja, preço) de cada loja; vazio grava uma checagem sem lojas.
    """
    stores = [{"name": n, "price": p, "airline": False, "separate": False} for n, p in sellers]
    option = outbound() | ({"sellers": stores} if sellers else {})
    price = min((Decimal(p) for _, p in sellers), default=Decimal("47772"))
    session.add(
        FlightQuote(flight_id=flight.id, price=price, airline="Azul", summary="Azul · direto",
                    options=json.dumps([option]),
                    captured_at=utcnow() - timedelta(days=days_ago))
    )  # fmt: skip
    session.commit()


def test_store_history_has_each_store_day_by_day(session: Session) -> None:
    """O histórico de cada loja sai das checagens guardadas, na ordem do preço de hoje."""
    flight = make_flight(session)
    quote_on(session, flight, 3, [])  # checagem de antes das lojas
    quote_on(session, flight, 2, [("maxmilhas", "23000"), ("Azul", "47772")])
    quote_on(session, flight, 1, [("Azul", "46000")])
    quote_on(
        session, flight, 0, [("123Milhas", "25578"), ("maxmilhas", "21748"), ("Azul", "47772")]
    )

    stores = flights.store_history(session, flight)

    today = utcnow().date()
    assert list(stores) == ["maxmilhas", "123Milhas", "Azul"]
    assert stores["maxmilhas"] == {
        today - timedelta(days=2): Decimal("23000"), today: Decimal("21748"),
    }  # fmt: skip
    assert stores["Azul"][today - timedelta(days=1)] == Decimal("46000")


def test_flight_chart_opens_with_lowest_and_average_and_can_show_each_store(
    client: TestClient, session: Session
) -> None:
    """O gráfico abre com o menor preço e o valor médio; "Por loja" mostra uma linha por loja."""
    flight = make_flight(session, typical_price_low=Decimal("40000"),
                         typical_price_high=Decimal("50000"))  # fmt: skip
    quote_on(session, flight, 1, [("maxmilhas", "23000"), ("Azul", "47772")])
    quote_on(session, flight, 0, [("maxmilhas", "21748"), ("Azul", "47772")])
    page = client.get(f"/voos/{flight.id}").text
    lowest = page[page.index('data-view="lowest"') : page.index('data-view="stores"')]
    stores = page[page.index('data-view="stores"') :]
    assert 'class="line line-best"' in lowest and 'class="line line-avg"' in lowest
    assert "line-s1" not in lowest
    assert 'data-view="stores" hidden' in page
    assert 'class="line line-s1"' in stores and 'class="line line-s2"' in stores
    assert "line-best" not in stores  # a loja mais barata já é o menor preço
    assert stores.index("maxmilhas") < stores.index("Azul")
    assert "Por loja" in page and "Menor preço e média" in page


def test_flight_chart_without_stores_has_no_toggle(client: TestClient, session: Session) -> None:
    """Sem lojas guardadas, o gráfico é só o do menor preço, sem a opção "Por loja"."""
    flight = make_flight(session)
    quote_on(session, flight, 0, [])
    page = client.get(f"/voos/{flight.id}").text
    assert 'class="line line-best"' in page
    assert "Por loja" not in page


def test_chart_without_best_line_labels_the_first_extra() -> None:
    """Sem a linha do menor preço, a 1ª linha a mais (a loja mais barata) ganha o rótulo."""
    from types import SimpleNamespace

    from app.services import history

    day = utcnow().date()
    days = [SimpleNamespace(day=day, prices={}, reference=Decimal("12"))]
    extra = [
        {"key": "s1", "name": "maxmilhas", "values": [Decimal("9")]},
        {"key": "s2", "name": "Azul", "values": [Decimal("11")]},
    ]
    chart = history.chart(days, None, None, "wide", extra=extra, best_line=False)
    assert [s["key"] for s in chart["series"]] == ["avg", "s1", "s2"]
    assert chart["series"][1]["end"]["label"] == "R$ 9"
    assert chart["series"][2]["end"]["label"] is None


def test_chart_extra_lines_have_no_end_label() -> None:
    """Linhas a mais (lojas) não ganham rótulo no fim, para não encavalar com os outros."""
    from types import SimpleNamespace

    from app.services import history

    day = utcnow().date()
    days = [SimpleNamespace(day=day, prices={0: Decimal("10")}, reference=Decimal("12"))]
    extra = [{"key": "s1", "name": "maxmilhas", "values": [Decimal("9")]}]
    chart = history.chart(days, SimpleNamespace(id=0), "Menor", "wide", extra=extra)
    assert [s["key"] for s in chart["series"]] == ["best", "avg", "s1"]
    assert chart["series"][2]["end"]["label"] is None
    assert [r["name"] for r in chart["points"][0]["rows"]] == ["Menor", "Valor médio", "maxmilhas"]


def test_link_opens_exactly_the_flight_pair_of_the_stores(
    session: Session, full_api: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """O link do voo passa a ser a página de compra da ida e volta escolhidas, não a busca geral.

    É a página do Google Voos com as lojas daquela ida e daquela volta, para comprar exatamente
    o voo que o app mostrou; não gasta busca a mais.
    """
    booking = BOOKING | {
        "search_metadata": {
            "google_flights_url": "https://www.google.com/travel/flights/booking?tfs=PAR"
        }
    }
    outbounds = OUTBOUNDS | {
        "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?tfs=LISTA"}
    }

    def handler(request: httpx.Request) -> httpx.Response:
        """Responde conforme o token, com o link de cada página.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        params = dict(request.url.params)
        full_api.append(params)
        if "booking_token" in params:
            return httpx.Response(200, json=booking)
        if "departure_token" in params:
            return httpx.Response(200, json=RETURNS)
        return httpx.Response(200, json=outbounds)

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    reading = serpapi_flights.fetch(session, trip())
    assert reading.google_url == "https://www.google.com/travel/flights/booking?tfs=PAR"
    assert len(full_api) == 3


def test_without_stores_the_link_stays_the_search(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se as lojas não vierem, o link continua sendo a busca do Google Voos."""
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    outbounds = OUTBOUNDS | {
        "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?tfs=LISTA"}
    }

    def handler(request: httpx.Request) -> httpx.Response:
        """A lista vem; a volta vem vazia.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        if "departure_token" in dict(request.url.params):
            return httpx.Response(200, json={"error": "Google Flights hasn't returned any results"})
        return httpx.Response(200, json=outbounds)

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    reading = serpapi_flights.fetch(session, trip())
    assert reading.google_url == "https://www.google.com/travel/flights?tfs=LISTA"
    assert reading.price == Decimal("47772")


@pytest.fixture
def br_empty_api(session: Session, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """SerpApi simulada em que o Google do Brasil volta "Fully empty" e o dos EUA traz tudo.

    Args:
        session: Sessão do banco.
        monkeypatch: Fixture do pytest para trocar o cliente HTTP.

    Returns:
        Lista com os parâmetros de cada busca feita (sem o account.json).
    """
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Vazio para gl=br; para gl=us, responde conforme o token.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        params = dict(request.url.params)
        if "engine" not in params:
            return httpx.Response(401)  # account.json: fica a contagem local
        calls.append(params)
        if params.get("gl") == "br":
            return httpx.Response(
                200, json={"error": "Google Flights hasn't returned any results for this query."}
            )
        if "booking_token" in params:
            return httpx.Response(200, json=BOOKING)
        if "departure_token" in params:
            return httpx.Response(200, json=RETURNS)
        return httpx.Response(200, json=OUTBOUNDS)

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


def test_empty_search_in_brazil_is_repeated_as_google_us_in_reais(
    session: Session, br_empty_api: list[dict]
) -> None:
    """Brasil vazio: repete como EUA (inglês, preço em reais) e segue nas etapas seguintes assim.

    O Google do Brasil às vezes volta "Fully empty" para um voo que existe; o dos EUA traz.
    Gasta 1 busca a mais, e só nesse caso.
    """
    reading = serpapi_flights.fetch(session, trip())
    assert [(c["gl"], c["hl"]) for c in br_empty_api] == [
        ("br", "pt-br"), ("us", "en"), ("us", "en"), ("us", "en"),
    ]  # fmt: skip
    assert all(c["currency"] == "BRL" for c in br_empty_api)
    assert reading.price == Decimal("21748")
    assert reading.options[0]["sellers"][0]["name"] == "maxmilhas"


def test_search_full_in_brazil_never_asks_google_us(session: Session, full_api: list[dict]) -> None:
    """Com o Brasil trazendo voos, nada muda: 3 buscas, todas como Brasil."""
    serpapi_flights.fetch(session, trip())
    searches = [c for c in full_api if c.get("engine")]
    assert len(searches) == 3
    assert {c["gl"] for c in searches} == {"br"}
