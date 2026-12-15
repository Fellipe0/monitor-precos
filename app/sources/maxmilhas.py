"""MaxMilhas: o voo lido direto na agência, pelo navegador do app, como mais uma loja.

O Google Voos (pela SerpApi) às vezes volta vazio para um voo que existe, ou sem as lojas.
A MaxMilhas mostra os mesmos voos com o preço dela e o da companhia aérea. O app abre a busca
dela no Chromium sem janela (app/sources/browser.py) e lê as respostas da API de ofertas que a
própria página chama, uma por companhia (/search/air-offer/offers/<busca>/azul, /gol...).

Não gasta a cota da SerpApi. Cada checagem abre a página uma vez (uns 25 s).
"""

import itertools
import logging
import re
from decimal import ROUND_HALF_UP, Decimal

from app.models import Flight
from app.sources import browser
from app.sources.serpapi_flights import Reading, _duration, _stops_text

log = logging.getLogger(__name__)

STORE = "MaxMilhas"
SEARCH = "https://www.maxmilhas.com.br/busca-passagens-aereas"
OFFERS = re.compile(r"^https://bff-mall\.maxmilhas\.com\.br/search/air-offer/offers/")
AIRLINES = {"AD": "Azul", "G3": "Gol", "LA": "LATAM", "JJ": "LATAM", "2Z": "Voepass"}
CENT = Decimal("0.01")


def search_url(flight: Flight) -> str:
    """Link da busca do voo na MaxMilhas (classe econômica).

    Args:
        flight: Voo monitorado.

    Returns:
        O link; cidade com vários aeroportos ("GRU,CGH") usa o primeiro.
    """
    trip = "RT" if flight.return_date else "OW"
    dates = [flight.outbound_date.isoformat()]
    if flight.return_date:
        dates.append(flight.return_date.isoformat())
    parts = [
        trip, flight.origin.split(",")[0], flight.destination.split(",")[0], *dates,
        str(flight.adults), str(flight.children), str(flight.infants), "EC",
    ]  # fmt: skip
    return "/".join([SEARCH, *parts])


def is_offers(url: str) -> bool:
    """Diz se a resposta é da API de ofertas da MaxMilhas.

    Args:
        url: Endereço da resposta.

    Returns:
        True para as ofertas de uma companhia.
    """
    return bool(OFFERS.match(url))


def _minutes(duration: str) -> int:
    """Minutos de uma duração ISO 8601 ("PT2H30M").

    Args:
        duration: Duração.

    Returns:
        Os minutos.
    """
    hours = re.search(r"(\d+)H", duration)
    minutes = re.search(r"(\d+)M", duration)
    return int(hours.group(1) if hours else 0) * 60 + int(minutes.group(1) if minutes else 0)


def _bound(bound: dict, price: Decimal) -> dict:
    """Um trecho (ida ou volta) no formato das opções do app.

    Os horários vêm com "Z", mas são o horário local do aeroporto (o AD 2524 sai 05:15 em
    Goiânia e aparece "05:15:00Z").

    Args:
        bound: Item de offers[].bounds.
        price: Preço total da oferta.

    Returns:
        Companhia, voos, horários, rota, duração, paradas, resumo e preço (texto).
    """
    segments = bound["segments"]
    codes = list(dict.fromkeys(s["marketingAirlineCode"] for s in segments))
    airline = " + ".join(AIRLINES.get(code, code) for code in codes)
    stops = int(bound.get("totalStops", len(segments) - 1))
    days = int(bound.get("daysDifference") or 0)
    return {
        "airline": airline,
        "numbers": " / ".join(
            f"{s['marketingAirlineCode']} {s['marketingFlightNumber']}" for s in segments
        ),
        "departure": segments[0]["departure"]["dateTime"][11:16],
        "arrival": segments[-1]["arrival"]["dateTime"][11:16] + (f" (+{days})" if days else ""),
        "route": " → ".join(
            [segments[0]["departure"]["locationCode"]]
            + [s["arrival"]["locationCode"] for s in segments]
        ),
        "duration": _duration(_minutes(bound.get("duration", ""))),
        "stops": stops,
        "summary": f"{airline} · {_stops_text(stops)}",
        "price": str(price),
    }


def _trips(offer: dict) -> list[dict]:
    """Os pares de ida e volta de uma oferta, todos com o mesmo preço.

    A oferta traz alternativas por trecho (bounds com o mesmo number: 0 é a ida, 1 a volta).

    Args:
        offer: Item de offers[].

    Returns:
        Cada par: companhia, ida, volta (None em só ida), preço e preço da companhia.

    Raises:
        KeyError: Oferta sem os campos esperados.
        TypeError: Oferta com formato estranho.
        ValueError: Oferta em outra moeda ou sem trechos.
    """
    total = offer["priceDetails"]["totalPrices"]
    if total.get("currencyCode", "BRL") != "BRL":
        raise ValueError("moeda")
    price = Decimal(str(total["total"])).quantize(CENT, ROUND_HALF_UP)
    airline_price = next(
        (
            Decimal(str(t["amount"])).quantize(CENT, ROUND_HALF_UP)
            for t in offer.get("thirdPartyOffers") or []
            if t.get("provider") == "airline" and t.get("currencyCode", "BRL") == "BRL"
        ),
        None,
    )
    outs = [_bound(b, price) for b in offer["bounds"] if b["number"] == 0]
    backs = [_bound(b, price) for b in offer["bounds"] if b["number"] == 1] or [None]
    if not outs:
        raise ValueError("sem ida")
    return [
        {"airline": out["airline"], "out": out, "back": back, "price": price,
         "airline_price": airline_price}
        for out, back in itertools.product(outs, backs)
    ]  # fmt: skip


def parse(responses: list[tuple[str, object]]) -> list[dict]:
    """Os pares de voos das respostas da API de ofertas, do mais barato para o mais caro.

    Args:
        responses: (endereço, JSON) que o navegador guardou.

    Returns:
        Cada par: companhia, ida, volta, preço total (reais) e preço da companhia (ou None).
    """
    trips: list[dict] = []
    for url, data in responses:
        offers = data.get("offers") if isinstance(data, dict) else None
        for offer in offers or []:
            try:
                trips.extend(_trips(offer))
            except (KeyError, TypeError, ValueError, ArithmeticError, IndexError):
                log.info("Oferta da MaxMilhas fora do formato em %s; ficou de fora", url)
    return sorted(trips, key=lambda t: t["price"])


def _match(trips: list[dict], best: dict) -> dict | None:
    """O par mais barato da MaxMilhas com os mesmos voos da opção do Google.

    Args:
        trips: Pares da MaxMilhas, do mais barato para o mais caro.
        best: Opção mais barata do Google Voos.

    Returns:
        O par, ou None se a MaxMilhas não tem esses voos.
    """
    back = (best.get("returning") or {}).get("numbers")
    for trip in trips:
        if trip["out"]["numbers"] != best.get("numbers"):
            continue
        if back is None or (trip["back"] or {}).get("numbers") == back:
            return trip
    return None


def add_to(reading: Reading, flight: Flight) -> None:
    """Lê o voo na MaxMilhas e põe ela nas lojas da opção mais barata.

    Com a opção do Google, entra o mesmo par de voos (no lugar da "maxmilhas" que o Google
    mostrou). Google vazio: o voo fica com o par mais barato da MaxMilhas (só direto, se o
    voo pede). Sem as lojas do Google, entra também o preço da companhia que a MaxMilhas
    mostra. Falha da MaxMilhas só vai para o log: fica o que o Google trouxe.

    Args:
        reading: Leitura do Google Voos; muda no lugar.
        flight: Voo monitorado.
    """
    url = search_url(flight)
    try:
        page = browser.visit(url, is_offers, quiet_seconds=8)  # as companhias chegam aos poucos
    except Exception as exc:  # navegador, rede, bloqueio: o Google basta
        log.warning("MaxMilhas falhou para o voo %s: %s", flight.id, exc)
        return
    trips = parse(page.responses)
    if not trips:
        log.info("MaxMilhas não trouxe ofertas para o voo %s (%s)", flight.id, page.final_url)
        return
    if flight.nonstop:
        trips = [t for t in trips if t["out"]["stops"] == 0 and not (t["back"] or {}).get("stops")]
    if reading.options:
        best = reading.options[0]
        trip = _match(trips, best)
        if trip is None:
            log.info("MaxMilhas não tem o voo %s do voo %s", best.get("numbers"), flight.id)
            return
        if not best.get("returning") and trip["back"]:
            best["returning"] = trip["back"]
    elif trips:
        trip = trips[0]
        best = dict(trip["out"], returning=trip["back"], sellers=[])
        reading.options, reading.airline = [best], trip["airline"]
    else:
        return
    sellers = [s for s in best.get("sellers") or [] if s["name"].lower() != STORE.lower()]
    sellers.append({"name": STORE, "price": str(trip["price"]), "airline": False,
                    "separate": False, "url": url})  # fmt: skip
    if trip["airline_price"] is not None and not any(s.get("airline") for s in sellers):
        sellers.append({"name": trip["airline"], "price": str(trip["airline_price"]),
                        "airline": True, "separate": False})  # fmt: skip
    sellers.sort(key=lambda s: Decimal(s["price"]))
    best["sellers"] = sellers
    if reading.price is None or Decimal(sellers[0]["price"]) <= Decimal(best["price"]):
        best["price"] = sellers[0]["price"]
        reading.price = Decimal(best["price"])
        reading.seller = sellers[0]["name"]
        reading.summary = f"{best['summary']} · {reading.seller}"
