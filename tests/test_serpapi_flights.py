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
        "currency": "BRL", "gl": "br", "hl": "pt-br", "sort_by": "2", "deep_search": "true",
    }  # fmt: skip


def test_search_asks_for_the_fully_loaded_list_sorted_by_price() -> None:
    """A busca pede a lista completa (como no navegador) e ordenada pelo menor preço.

    Sem deep_search a SerpApi devolve a lista antes de o Google carregar as agências, e o
    preço vira o da companhia (R$ 47.772 em vez dos R$ 21.748 de uma agência).
    """
    params = serpapi_flights.params(flight())
    assert params["deep_search"] == "true"
    assert params["sort_by"] == "2"  # 2 = "Menores preços" do Google Voos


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
    assert serpapi.usage_this_month(session) == len(api) == 2  # a volta veio sem lojas


def test_search_waits_for_the_slower_deep_search() -> None:
    """A busca completa demora mais: o cliente espera até 90 s antes de desistir."""
    with serpapi._client() as client:
        assert client.timeout.read == 90


def test_fetch_without_key_is_refused(session: Session) -> None:
    """Sem chave da SerpApi não dá para checar voo."""
    with pytest.raises(SourceDisabled):
        serpapi_flights.fetch(session, flight())
