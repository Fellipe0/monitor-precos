"""MaxMilhas: o voo lido direto na agência, pelo navegador do app, como mais uma loja.

As respostas da API de ofertas ficam em tests/fixtures/maxmilhas/ (reduzidas, sem tokens).
"""

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlmodel import Session

from app.models import Flight
from app.sources import browser, maxmilhas
from app.sources.browser import Visit
from app.sources.fetcher import FetchError
from app.sources.serpapi_flights import Reading
from helpers import FIXTURES, make_flight

OFFERS = "https://bff-mall.maxmilhas.com.br/search/air-offer/offers/00000000-0000-0000-0000-000000000000/"


def payloads(*airlines: str) -> list[tuple[str, object]]:
    """Respostas da API de ofertas, como o navegador do app guarda.

    Args:
        *airlines: Arquivos a usar ("azul", "latam", "gol", "mix"); padrão: todos.

    Returns:
        (endereço, JSON) de cada companhia.
    """
    names = airlines or ("azul", "latam", "gol", "mix")
    folder = FIXTURES / "maxmilhas"
    return [
        (OFFERS + n, json.loads((folder / f"offers-{n}.json").read_text("utf-8"))) for n in names
    ]


def maceio(session: Session, **fields: object) -> Flight:
    """Goiânia ⇄ Maceió, 8 adultos, só direto: o voo que motivou a MaxMilhas.

    Args:
        session: Sessão do banco.
        **fields: Campos do voo que mudam o padrão.

    Returns:
        O voo salvo.
    """
    base = {
        "origin": "GYN", "origin_name": "Goiânia", "destination": "MCZ",
        "destination_name": "Maceió", "outbound_date": date(2027, 10, 28),
        "return_date": date(2027, 11, 2), "adults": 8, "nonstop": True,
    }  # fmt: skip
    return make_flight(session, **{**base, **fields})


def google_option(**extra: object) -> dict:
    """A opção mais barata que o Google Voos trouxe: AD 2524, com as lojas do Google.

    Args:
        **extra: Campos que mudam o padrão.

    Returns:
        A opção, no formato que o app guarda.
    """
    return {
        "airline": "Azul", "numbers": "AD 2524", "departure": "05:15", "arrival": "07:45",
        "route": "GYN → MCZ", "duration": "2h30", "stops": 0, "summary": "Azul · direto",
        "price": "47772",
        "sellers": [
            {"name": "Azul", "price": "47772", "airline": True, "separate": False},
            {"name": "maxmilhas", "price": "23955", "airline": False, "separate": False},
            {"name": "Decolar", "price": "41613", "airline": False, "separate": False},
        ],
        "returning": {"airline": "Azul", "numbers": "AD 2525", "departure": "08:25",
                      "arrival": "11:00", "price": "47772"},
    } | extra  # fmt: skip


def test_search_link_has_the_route_dates_and_people(session: Session) -> None:
    """O link da busca na MaxMilhas leva rota, datas, pessoas e classe econômica."""
    assert maxmilhas.search_url(maceio(session)) == (
        "https://www.maxmilhas.com.br/busca-passagens-aereas/RT/GYN/MCZ/2027-10-28/2027-11-02/8/0/0/EC"
    )
    one_way = maceio(session, return_date=None, adults=2, children=1, infants=1)
    assert maxmilhas.search_url(one_way) == (
        "https://www.maxmilhas.com.br/busca-passagens-aereas/OW/GYN/MCZ/2027-10-28/2/1/1/EC"
    )


def test_search_link_uses_the_first_airport_of_a_city(session: Session) -> None:
    """Cidade com vários aeroportos ("GRU,CGH") busca pelo primeiro."""
    assert "/RT/GRU/LIS/" in maxmilhas.search_url(make_flight(session))


def test_only_the_offers_api_is_kept() -> None:
    """Só as respostas da API de ofertas interessam ao navegador."""
    assert maxmilhas.is_offers(OFFERS + "azul")
    assert not maxmilhas.is_offers("https://bff-mall.maxmilhas.com.br/hangar/date-range")
    assert not maxmilhas.is_offers("https://www.google-analytics.com/collect")


def test_each_offer_becomes_every_pair_of_outbound_and_return_it_allows() -> None:
    """Cada oferta vira todos os pares de ida e volta que permite, do mais barato ao mais caro."""
    trips = maxmilhas.parse(payloads())
    assert [(t["out"]["numbers"], t["back"]["numbers"], t["price"]) for t in trips] == [
        ("G3 2061 / G3 1916", "G3 1917 / G3 2062", Decimal("12900.96")),
        ("AD 2524", "AD 2525", Decimal("23954.88")),
        ("LA 3457 / LA 3448", "LA 3363 / LA 4788", Decimal("27057.75")),
        ("AD 2775 / AD 4556", "AD 2525", Decimal("36216.64")),
        ("AD 2791 / AD 4556", "AD 2525", Decimal("36216.64")),
        ("AD 2524", "AD 2525", Decimal("47771.36")),
    ]


def test_the_trip_keeps_the_airline_price_and_the_local_times() -> None:
    """O par guarda o preço da própria companhia e os horários locais, como o Google mostra."""
    trip = maxmilhas.parse(payloads("azul"))[0]
    assert trip["airline"] == "Azul" and trip["airline_price"] == Decimal("47771.36")
    assert trip["out"] | {} == {
        "airline": "Azul", "numbers": "AD 2524", "departure": "05:15", "arrival": "07:45",
        "route": "GYN → MCZ", "duration": "2h30", "stops": 0, "summary": "Azul · direto",
        "price": "23954.88",
    }  # fmt: skip
    late = maxmilhas.parse(payloads("azul"))[1]["out"]
    assert late["arrival"] == "09:35 (+1)" and late["stops"] == 1
    assert late["route"] == "GYN → REC → MCZ" and late["duration"] == "21h35"


def test_one_way_offer_has_no_return() -> None:
    """Oferta de só ida não tem volta."""
    data = json.loads((FIXTURES / "maxmilhas" / "offers-azul.json").read_text("utf-8"))
    data["offers"] = [dict(data["offers"][1], bounds=data["offers"][1]["bounds"][:1])]
    (trip,) = maxmilhas.parse([(OFFERS + "azul", data)])
    assert trip["back"] is None and trip["out"]["numbers"] == "AD 2524"


def test_broken_offer_is_skipped_and_the_rest_stays() -> None:
    """Oferta sem preço ou com formato estranho fica de fora, sem perder as outras."""
    data = json.loads((FIXTURES / "maxmilhas" / "offers-azul.json").read_text("utf-8"))
    data["offers"][0]["priceDetails"] = {}
    data["offers"][2]["bounds"] = "?"
    trips = maxmilhas.parse([(OFFERS + "azul", data), (OFFERS + "x", ["não é ofertas"])])
    assert [t["price"] for t in trips] == [Decimal("23954.88")]


def test_offer_not_in_reais_is_skipped() -> None:
    """Oferta em outra moeda fica de fora: o app guarda tudo em reais."""
    data = json.loads((FIXTURES / "maxmilhas" / "offers-gol.json").read_text("utf-8"))
    data["offers"][0]["priceDetails"]["totalPrices"]["currencyCode"] = "USD"
    assert maxmilhas.parse([(OFFERS + "gol", data)]) == []


def visit_with(monkeypatch: pytest.MonkeyPatch, answers: list[tuple[str, object]]) -> list[str]:
    """Troca o navegador do app por um que devolve as respostas dadas.

    Args:
        monkeypatch: Fixture do pytest para trocar browser.visit.
        answers: Respostas da API de ofertas que a visita "pega".

    Returns:
        Os endereços que o app abriu.
    """
    opened: list[str] = []

    def visit(url: str, wanted, **kwargs: object) -> Visit:
        """Visita falsa: guarda o endereço e devolve as respostas pedidas.

        Args:
            url: Endereço aberto.
            wanted: Filtro das respostas.
            **kwargs: Ignorados.

        Returns:
            A visita com as respostas que passam no filtro.
        """
        opened.append(url)
        return Visit("<html></html>", url, 200, [a for a in answers if wanted(a[0])])

    monkeypatch.setattr(browser, "visit", visit)
    return opened


def test_maxmilhas_joins_the_stores_of_the_same_flight(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A MaxMilhas entra nas lojas do mesmo par de voos, no lugar da que o Google mostrou."""
    opened = visit_with(monkeypatch, payloads())
    reading = Reading(
        price=Decimal("23955"), airline="Azul", seller="maxmilhas",
        summary="Azul · direto · maxmilhas", options=[google_option(price="23955")],
    )  # fmt: skip
    maxmilhas.add_to(reading, maceio(session))
    assert opened == [maxmilhas.search_url(maceio(session))]
    sellers = reading.options[0]["sellers"]
    assert [(s["name"], s["price"]) for s in sellers] == [
        ("MaxMilhas", "23954.88"), ("Decolar", "41613"), ("Azul", "47772"),
    ]  # fmt: skip
    assert sellers[0]["url"] == opened[0] and not sellers[0]["airline"]
    assert reading.price == Decimal("23954.88") and reading.options[0]["price"] == "23954.88"
    assert reading.seller == "MaxMilhas" and reading.summary == "Azul · direto · MaxMilhas"


def test_maxmilhas_more_expensive_than_google_keeps_the_cheapest(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MaxMilhas mais cara que outra loja entra na lista sem mudar o menor preço."""
    data = payloads("azul")
    data[0][1]["offers"][1]["priceDetails"]["totalPrices"]["total"] = 45000
    visit_with(monkeypatch, data)
    option = google_option(price="41613")
    option["sellers"] = [s for s in option["sellers"] if s["name"] != "maxmilhas"]
    reading = Reading(price=Decimal("41613"), airline="Azul", seller="Decolar",
                      summary="Azul · direto · Decolar", options=[option])  # fmt: skip
    maxmilhas.add_to(reading, maceio(session))
    assert [s["name"] for s in reading.options[0]["sellers"]] == ["Decolar", "MaxMilhas", "Azul"]
    assert reading.price == Decimal("41613") and reading.seller == "Decolar"


def test_google_without_stores_gets_maxmilhas_and_the_airline_price(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem as lojas do Google, o voo fica com a MaxMilhas e o preço da companhia que ela mostra."""
    visit_with(monkeypatch, payloads())
    option = google_option(sellers=[], returning=None)
    reading = Reading(price=Decimal("47772"), airline="Azul", summary="Azul · direto",
                      options=[option])  # fmt: skip
    maxmilhas.add_to(reading, maceio(session))
    best = reading.options[0]
    assert [(s["name"], s["price"], s["airline"]) for s in best["sellers"]] == [
        ("MaxMilhas", "23954.88", False), ("Azul", "47771.36", True),
    ]  # fmt: skip
    assert best["returning"]["numbers"] == "AD 2525"  # a volta que a MaxMilhas casou
    assert reading.price == Decimal("23954.88")


def test_google_empty_takes_the_cheapest_nonstop_flight_of_maxmilhas(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google vazio: o voo fica com o par direto mais barato da MaxMilhas."""
    visit_with(monkeypatch, payloads())
    reading = Reading()
    maxmilhas.add_to(reading, maceio(session))
    assert reading.price == Decimal("23954.88")
    assert reading.airline == "Azul" and reading.seller == "MaxMilhas"
    assert reading.summary == "Azul · direto · MaxMilhas"
    (best,) = reading.options
    assert best["numbers"] == "AD 2524" and best["returning"]["numbers"] == "AD 2525"
    assert [s["name"] for s in best["sellers"]] == ["MaxMilhas", "Azul"]


def test_google_empty_with_stops_allowed_takes_the_cheapest_of_all(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem a exigência de voo direto, vale o par mais barato, com ou sem parada."""
    visit_with(monkeypatch, payloads())
    reading = Reading()
    maxmilhas.add_to(reading, maceio(session, nonstop=False))
    assert reading.price == Decimal("12900.96") and reading.airline == "Gol"
    assert reading.summary == "Gol · 1 parada · MaxMilhas"


def test_maxmilhas_without_the_flight_leaves_the_reading_as_it_was(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MaxMilhas sem o mesmo voo não mexe na leitura do Google."""
    visit_with(monkeypatch, payloads("gol", "latam"))
    reading = Reading(price=Decimal("47772"), airline="Azul", summary="Azul · direto",
                      options=[google_option()])  # fmt: skip
    before = json.dumps(reading.options)
    maxmilhas.add_to(reading, maceio(session))
    assert json.dumps(reading.options) == before and reading.price == Decimal("47772")


def test_maxmilhas_failing_keeps_the_google_reading(
    session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Navegador falhando ou MaxMilhas fora do ar: fica o que o Google trouxe, e vai para o log."""

    def broken(url: str, wanted, **kwargs: object) -> Visit:
        """Visita que falha.

        Args:
            url: Endereço.
            wanted: Filtro.
            **kwargs: Ignorados.

        Raises:
            FetchError: Sempre.
        """
        raise FetchError("net::ERR_TIMED_OUT")

    monkeypatch.setattr(browser, "visit", broken)
    reading = Reading()
    maxmilhas.add_to(reading, maceio(session))
    assert reading.price is None
    assert "MaxMilhas" in caplog.text and "ERR_TIMED_OUT" in caplog.text


def test_maxmilhas_with_no_offers_says_so_in_the_log(
    session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Página da MaxMilhas sem ofertas (bloqueio, busca sem voos) fica registrada no log."""
    caplog.set_level("INFO")
    visit_with(monkeypatch, [])
    maxmilhas.add_to(Reading(), maceio(session))
    assert "MaxMilhas não trouxe ofertas" in caplog.text


def test_google_empty_and_only_flights_with_stops_keeps_it_empty(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Voo só direto e a MaxMilhas só com paradas: a leitura continua vazia."""
    visit_with(monkeypatch, payloads("gol", "latam"))
    reading = Reading()
    maxmilhas.add_to(reading, maceio(session))
    assert reading.price is None and reading.options == []


def test_offer_without_outbound_is_skipped() -> None:
    """Oferta só com a volta fica de fora."""
    data = json.loads((FIXTURES / "maxmilhas" / "offers-gol.json").read_text("utf-8"))
    data["offers"][0]["bounds"] = data["offers"][0]["bounds"][1:]
    assert maxmilhas.parse([(OFFERS + "gol", data)]) == []
