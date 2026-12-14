"""Google Voos via SerpApi (engine google_flights): o menor preço da viagem, as opções e as lojas.

Usa a mesma cota do Google Shopping (app/sources/serpapi.py). Cada checagem faz:

1. a lista de voos (ida), que o app ordena por preço;
2. em ida e volta, as voltas do voo mais barato (departure_token), para achar a mais barata;
3. as opções de reserva desse par (booking_token): todas as lojas (agências e a companhia)
   que vendem o mesmo voo, com o preço de cada uma.

Ida e volta gasta 3 buscas por checagem; só ida, 2 (a lista já traz o booking_token). As lojas
ficam guardadas na opção mais barata, e ver a lista depois não gasta nada. O preço é o total
para todas as pessoas, em reais; com as lojas, é o da loja mais barata.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session

from app.models import Flight
from app.sources import serpapi
from app.sources.base import SourceDisabled

log = logging.getLogger(__name__)

TOP_OPTIONS = 3
# Brasil primeiro (é onde aparecem as agências brasileiras); se o Google do Brasil voltar vazio
# ("Fully empty", visto com GYN → MCZ em 2027 para um voo que existe), repete como EUA, com o
# preço ainda em reais, e segue assim nas etapas seguintes da mesma checagem.
REGIONS = ({"gl": "br", "hl": "pt-br"}, {"gl": "us", "hl": "en"})
TOKENS = ("departure_token", "booking_token")
SEARCHES_ROUND_TRIP = 3
SEARCHES_ONE_WAY = 2


class _NoReturn(Exception):
    """A busca das voltas não trouxe nenhuma com token de reserva."""


@dataclass
class Reading:
    """O que uma checagem do Google Voos trouxe.

    Attributes:
        price: Menor preço da viagem, ou None sem voos.
        airline: Companhia da opção mais barata.
        seller: Loja mais barata do voo mais barato ("" quando as lojas não vieram).
        summary: Resumo da opção mais barata ("TAP · direto · maxmilhas").
        options: As melhores opções, da mais barata para a mais cara.
        typical: Faixa de preço normal do Google para a viagem (início, fim).
        price_level: O que o Google diz do preço: "low", "typical" ou "high".
        google_url: A mesma busca no Google Voos.
    """

    price: Decimal | None = None
    airline: str = ""
    seller: str = ""
    summary: str = ""
    options: list[dict] = field(default_factory=list)
    typical: tuple[Decimal, Decimal] | None = None
    price_level: str | None = None
    google_url: str | None = None


def params(flight: Flight, region: dict | None = None) -> dict:
    """Parâmetros da busca do voo no Google Voos.

    Args:
        flight: Voo monitorado.
        region: País e idioma do Google (gl, hl); padrão: Brasil em português.

    Returns:
        Os parâmetros, sem a chave.
    """
    query = {
        "engine": "google_flights",
        "departure_id": flight.origin,
        "arrival_id": flight.destination,
        "outbound_date": flight.outbound_date.isoformat(),
    }
    if flight.return_date is not None:
        query["return_date"] = flight.return_date.isoformat()
    query |= {
        "type": "1" if flight.return_date is not None else "2",
        "adults": flight.adults,
        "children": flight.children,
        "infants_on_lap": flight.infants,
        "stops": "1" if flight.nonstop else "0",  # 1 = só direto; 0 = qualquer
        "currency": "BRL",
        **(region or REGIONS[0]),
        # Sem deep_search nem sort_by: com qualquer um deles o Google Voos devolveu a busca
        # vazia (8 adultos, só direto). O preço das agências vem das lojas (booking_options).
    }
    return query


def _clock(moment: str) -> datetime:
    """Lê o horário que a SerpApi manda ("2027-03-12 21:55").

    Args:
        moment: Data e hora.

    Returns:
        O momento.
    """
    return datetime.strptime(moment, "%Y-%m-%d %H:%M")


def _duration(minutes: int) -> str:
    """Duração em horas e minutos ("9h15").

    Args:
        minutes: Minutos.

    Returns:
        O texto.
    """
    return f"{minutes // 60}h{minutes % 60:02d}"


def _stops_text(stops: int) -> str:
    """Paradas em português.

    Args:
        stops: Número de paradas.

    Returns:
        "direto", "1 parada" ou "N paradas".
    """
    return "direto" if stops == 0 else f"{stops} parada{'s' if stops > 1 else ''}"


def _option(item: dict) -> dict:
    """Uma opção da lista, no formato que o app guarda e mostra.

    Args:
        item: Item de best_flights ou other_flights.

    Returns:
        Companhia, voos, horários, rota, duração, paradas, resumo e preço (texto).
    """
    legs = item["flights"]
    airlines = list(dict.fromkeys(leg["airline"] for leg in legs))
    departure, arrival = (
        _clock(legs[0]["departure_airport"]["time"]),
        _clock(legs[-1]["arrival_airport"]["time"]),
    )
    days = (arrival.date() - departure.date()).days
    stops = len(legs) - 1
    airline = " + ".join(airlines)
    return {
        "airline": airline,
        "numbers": " / ".join(leg.get("flight_number", "") for leg in legs),
        "departure": departure.strftime("%H:%M"),
        "arrival": arrival.strftime("%H:%M") + (f" (+{days})" if days else ""),
        "route": " → ".join(
            [legs[0]["departure_airport"]["id"]] + [leg["arrival_airport"]["id"] for leg in legs]
        ),
        "duration": _duration(item.get("total_duration") or sum(leg["duration"] for leg in legs)),
        "stops": stops,
        "summary": f"{airline} · {_stops_text(stops)}",
        "price": str(item["price"]),
    } | {token: item[token] for token in TOKENS if item.get(token)}


def public(option: dict) -> dict:
    """A opção sem os tokens da SerpApi, para mandar ao celular.

    Args:
        option: Opção guardada.

    Returns:
        Uma cópia sem departure_token e booking_token.
    """
    return {k: v for k, v in option.items() if k not in TOKENS}


def _flights(data: dict) -> list[dict]:
    """Os voos com preço de uma resposta, do mais barato para o mais caro.

    Args:
        data: Resposta da SerpApi.

    Returns:
        Os itens de best_flights e other_flights que têm preço.
    """
    items = [
        i for i in data.get("best_flights", []) + data.get("other_flights", []) if i.get("price")
    ]
    return sorted(items, key=lambda i: i["price"])


def _store(option: dict) -> dict | None:
    """Uma loja das opções de reserva, no formato que o app guarda.

    Bilhetes separados (ida numa loja, volta noutra) somam os dois preços.

    Args:
        option: Item de booking_options.

    Returns:
        Nome, preço (texto), se é a companhia e se são bilhetes separados; None sem preço.
    """
    parts = (
        [option.get("departing") or {}, option.get("returning") or {}]
        if option.get("separate_tickets")
        else [option.get("together") or {}]
    )
    if not all(p.get("price") for p in parts):
        return None
    names = list(dict.fromkeys(str(p.get("book_with") or "?") for p in parts))
    return {
        "name": " + ".join(names),
        "price": str(sum(Decimal(str(p["price"])) for p in parts)),
        "airline": all(bool(p.get("airline")) for p in parts),
        "separate": bool(option.get("separate_tickets")),
    }


class _Search:
    """As buscas de uma checagem, com o Google do Brasil e, se ele voltar vazio, o dos EUA.

    Attributes:
        session: Sessão do banco.
        flight: Voo monitorado.
        region: Índice em REGIONS do Google em uso.
    """

    def __init__(self, session: Session, flight: Flight) -> None:
        """Começa com o Google do Brasil.

        Args:
            session: Sessão do banco.
            flight: Voo monitorado.
        """
        self.session, self.flight, self.region = session, flight, 0

    def call(self, extra: dict, full: Callable[[dict], bool]) -> dict:
        """Faz a busca; vazia, repete com o próximo Google (1 busca a mais) e fica nele.

        Args:
            extra: Parâmetros além dos do voo (tokens).
            full: Diz se a resposta trouxe o que a etapa precisa.

        Returns:
            A resposta da SerpApi ({} quando veio vazia).
        """
        data = serpapi.call(self.session, params(self.flight, REGIONS[self.region]) | extra)
        if full(data) or self.region == len(REGIONS) - 1:
            return data
        self.region += 1
        log.info(
            "Google Voos (%s) voltou vazio para o voo %s; repetindo como %s.",
            REGIONS[self.region - 1]["gl"],
            self.flight.id,
            REGIONS[self.region]["gl"],
        )
        return serpapi.call(self.session, params(self.flight, REGIONS[self.region]) | extra)


def _local_link(url: str | None) -> str | None:
    """O link do Google Voos aberto como Brasil, em português (o tfs é o mesmo em todo país).

    Args:
        url: Link que a SerpApi devolveu.

    Returns:
        O link com hl=pt-br e gl=br, ou None.
    """
    if not url:
        return url
    for key, value in REGIONS[0].items():
        url = re.sub(rf"([?&]){key}=[^&]*", rf"\g<1>{key}={value}", url)
    return url


def _sellers(search: _Search, option: dict) -> tuple[list[dict], dict | None, str | None]:
    """Busca as lojas que vendem o voo (1 busca em só ida, 2 em ida e volta).

    Em ida e volta, a volta usada é a mais barata para essa ida.

    Args:
        search: As buscas da checagem.
        option: Opção de ida com departure_token ou booking_token.

    Returns:
        As lojas, da mais barata para a mais cara, a volta usada (None em só ida) e a página de
        compra do Google Voos para exatamente esse voo (None se não veio).

    Raises:
        _NoReturn: Nenhuma volta com token de reserva.
        QuotaExceededError: Nenhuma chave tem cota no mês.
    """
    returning = None
    token = option.get("booking_token")
    if token is None:
        data = search.call(
            {"departure_token": option["departure_token"]},
            lambda d: any(i.get("booking_token") for i in _flights(d)),
        )
        returns = [i for i in _flights(data) if i.get("booking_token")]
        if not returns:
            raise _NoReturn
        returning = public(_option(returns[0]))
        token = returns[0]["booking_token"]
    data = search.call({"booking_token": token}, lambda d: bool(d.get("booking_options")))
    stores = [s for s in map(_store, data.get("booking_options", [])) if s is not None]
    stores.sort(key=lambda s: Decimal(s["price"]))
    return (
        stores,
        returning,
        _local_link((data.get("search_metadata") or {}).get("google_flights_url")),
    )


def parse(data: dict) -> Reading:
    """Transforma a resposta do Google Voos numa leitura.

    Args:
        data: Resposta da SerpApi ({} quando veio sem resultados).

    Returns:
        A leitura; sem preço quando não há voo com preço.
    """
    items = _flights(data)
    insights = data.get("price_insights") or {}
    typical = insights.get("typical_price_range") or []
    reading = Reading(
        typical=(Decimal(str(typical[0])), Decimal(str(typical[1]))) if len(typical) == 2 else None,
        price_level=insights.get("price_level"),
        google_url=(data.get("search_metadata") or {}).get("google_flights_url"),
    )
    if items:
        reading.options = [_option(i) for i in items[:TOP_OPTIONS]]
        best = reading.options[0]
        reading.price = Decimal(best["price"])
        reading.airline, reading.summary = best["airline"], best["summary"]
    return reading


def _add_sellers(search: _Search, reading: Reading) -> None:
    """Põe as lojas do voo mais barato na leitura; se falharem, fica o preço da lista.

    Args:
        search: As buscas da checagem.
        reading: Leitura com as opções; muda no lugar.
    """
    best = reading.options[0] if reading.options else {}
    if not any(best.get(token) for token in TOKENS):
        return
    try:
        stores, returning, url = _sellers(search, best)
    except _NoReturn:
        best["sellers"], best["returning"] = [], None
        return
    except Exception as exc:  # cota, rede, resposta estranha: o preço da lista basta
        log.warning("Lojas do voo %s não vieram: %s", search.flight.id, exc)
        return
    best["sellers"], best["returning"] = stores, returning
    if stores and Decimal(stores[0]["price"]) <= Decimal(best["price"]):
        best["price"] = stores[0]["price"]
        reading.price = Decimal(best["price"])
    if stores:
        if url:  # a página de compra deste par de voos, com as lojas dele
            reading.google_url = url
        reading.seller = stores[0]["name"]
        reading.summary = f"{best['summary']} · {reading.seller}"


def fetch(session: Session, flight: Flight) -> Reading:
    """Checa o voo no Google Voos: a lista e as lojas do mais barato (até 3 buscas da cota).

    Args:
        session: Sessão do banco.
        flight: Voo monitorado.

    Returns:
        A leitura.

    Raises:
        SourceDisabled: Nenhuma chave da SerpApi cadastrada.
        QuotaExceededError: Nenhuma chave tem cota no mês.
    """
    if not serpapi.enabled(session):
        raise SourceDisabled("Nenhuma chave da SerpApi cadastrada")
    search = _Search(session, flight)
    reading = parse(search.call({}, lambda d: bool(_flights(d))))
    reading.google_url = _local_link(reading.google_url)
    _add_sellers(search, reading)
    return reading
