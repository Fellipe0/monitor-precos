"""Leitura do Google Voos pela SerpApi: parâmetros da busca e o que vem na resposta."""

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlmodel import Session

from app.models import Flight, SerpApiKey
from app.sources import serpapi, serpapi_flights
from app.sources.base import SourceDisabled
from helpers import FIXTURES


def load() -> dict:
    """Resposta do Google Voos salva em tests/fixtures/json/serpapi_flights.json.

    Returns:
        O JSON lido.
    """
    return json.loads((FIXTURES / "json" / "serpapi_flights.json").read_text(encoding="utf-8"))


def flight(**fields: object) -> Flight:
    """Voo de exemplo (não salvo): São Paulo ⇄ Lisboa.

    Args:
        **fields: Campos que mudam o padrão.

    Returns:
        O voo.
    """
    base = {
        "origin": "GRU,CGH", "origin_name": "São Paulo", "destination": "LIS",
        "destination_name": "Lisboa", "outbound_date": date(2027, 3, 12),
        "return_date": date(2027, 3, 26), "adults": 2, "children": 1, "nonstop": True,
    }  # fmt: skip
    return Flight(**{**base, **fields})


def test_round_trip_search_sends_route_dates_people_and_brazilian_currency() -> None:
    """Ida e volta manda as duas datas, as pessoas, só direto e reais."""
    params = serpapi_flights.params(flight())
    assert params == {
        "engine": "google_flights", "departure_id": "GRU,CGH", "arrival_id": "LIS",
        "outbound_date": "2027-03-12", "return_date": "2027-03-26", "type": "1",
        "adults": 2, "children": 1, "infants_on_lap": 0, "stops": "1",
        "currency": "BRL", "gl": "br", "hl": "pt-br",
    }  # fmt: skip


def test_search_leaves_out_the_options_that_empty_the_google_results() -> None:
    """A busca não manda deep_search nem sort_by: com qualquer um deles o Google Voos volta vazio.

    Com 8 adultos, só direto, GYN → MCZ, a SerpApi respondeu "Google Flights hasn't returned
    any results" com deep_search=true e também com sort_by=2; sem os dois, trouxe o voo. O
    preço das agências vem das lojas (booking_options), e a ordem por preço é feita no app.
    """
    params = serpapi_flights.params(flight())
    assert "deep_search" not in params
    assert "sort_by" not in params


def test_one_way_search_has_no_return_date_and_any_stops() -> None:
    """Só ida não manda volta; sem "só direto", aceita qualquer número de paradas."""
    params = serpapi_flights.params(flight(return_date=None, nonstop=False))
    assert params["type"] == "2"
    assert "return_date" not in params
    assert params["stops"] == "0"


def test_reading_takes_the_cheapest_option_among_all_results() -> None:
    """O menor preço sai de todas as opções, das "melhores" e das outras."""
    reading = serpapi_flights.parse(load())
    assert reading.price == Decimal("6990")
    assert [o["price"] for o in reading.options] == ["6990", "7842", "8215"]
    assert reading.airline == "Iberia"
    assert reading.summary == "Iberia · 1 parada"


def test_option_describes_airline_flights_times_and_stops() -> None:
    """Cada opção diz companhia, voos, horários, rota, duração e paradas."""
    direct = serpapi_flights.parse(load()).options[1]
    assert direct == {
        "airline": "TAP Air Portugal", "numbers": "TP 82", "departure": "21:55",
        "arrival": "11:10 (+1)", "route": "GRU → LIS", "duration": "9h15", "stops": 0,
        "summary": "TAP Air Portugal · direto", "price": "7842",
        "departure_token": "TOKEN-TAP",
    }  # fmt: skip
    layover = serpapi_flights.parse(load()).options[0]
    assert layover["numbers"] == "IB 6824 / IB 3100"
    assert layover["route"] == "GRU → MAD → LIS"
    assert layover["duration"] == "17h20"


def test_reading_keeps_google_price_insights_and_link() -> None:
    """A faixa normal, o nível de preço e o link do Google Voos vêm junto."""
    reading = serpapi_flights.parse(load())
    assert reading.typical == (Decimal("7900"), Decimal("9600"))
    assert reading.price_level == "low"
    assert reading.google_url.startswith("https://www.google.com/travel/flights")


def test_reading_without_flights_has_no_price() -> None:
    """Sem voos (ou resposta vazia) a leitura vem sem preço."""
    reading = serpapi_flights.parse({})
    assert reading.price is None
    assert reading.options == []
    assert reading.typical is None


@pytest.fixture
def api(session: Session, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """SerpApi simulada com uma chave; responde o Google Voos do fixture.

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
        """Responde a busca do Google Voos.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=load())

    monkeypatch.setattr(
        serpapi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    return calls


def test_fetch_counts_every_search_in_the_shared_quota(session: Session, api: list[dict]) -> None:
    """Cada busca da checagem (a lista e as das lojas) conta na mesma cota dos produtos."""
    reading = serpapi_flights.fetch(session, flight())
    assert reading.price == Decimal("6990")
    assert api[0]["engine"] == "google_flights"
    assert api[1]["departure_token"] == "TOKEN-IB"
    # a volta veio sem lojas no Brasil e foi repetida como EUA: 3 buscas
    assert serpapi.usage_this_month(session) == len(api) == 3
    assert api[2]["gl"] == "us" and api[2]["departure_token"] == "TOKEN-IB"


def test_search_waits_for_the_slow_flight_search() -> None:
    """A busca do Google Voos pode demorar: o cliente espera até 90 s antes de desistir."""
    with serpapi._client() as client:
        assert client.timeout.read == 90


def test_fetch_without_key_is_refused(session: Session) -> None:
    """Sem chave da SerpApi não dá para checar voo."""
    with pytest.raises(SourceDisabled):
        serpapi_flights.fetch(session, flight())


def test_each_search_is_logged_with_its_id_and_what_came_back(
    session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """O log guarda o id da busca na SerpApi e o que veio nela, sem a chave, mesmo com erro.

    Com o id dá para abrir a busca depois no histórico da SerpApi, de graça, e conferir se
    veio algo que o app não leu.
    """
    session.add(SerpApiKey(key="chave-teste-0001"))
    session.commit()
    empty = {
        "search_metadata": {"id": "6a1b2c3d", "status": "Success"},
        "search_parameters": {"engine": "google_flights"},
        "error": "Google Flights hasn't returned any results for this query.",
    }
    monkeypatch.setattr(
        serpapi,
        "_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=empty))
        ),
    )
    caplog.set_level("INFO", logger="app.sources.serpapi")
    assert serpapi_flights.fetch(session, flight()).price is None
    text = caplog.text
    assert "6a1b2c3d" in text
    assert "error" in text and "search_metadata" in text  # os campos que vieram
    assert "chave-teste-0001" not in text
