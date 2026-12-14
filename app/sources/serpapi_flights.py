"""Google Voos via SerpApi (engine google_flights): o menor preço da viagem e as opções.

Cada checagem é 1 busca da mesma cota do Google Shopping (app/sources/serpapi.py). Em ida e
volta, o preço da lista já é o da viagem inteira; ver as voltas de uma ida custaria mais uma
busca (departure_token), então a lista guarda só os voos de ida. O preço é o total para todas
as pessoas, em reais, e é o menor entre as opções de reserva que o Google mostra (agências
incluídas): a busca pede a lista completa (deep_search) ordenada por preço.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session

from app.models import Flight
from app.sources import serpapi
from app.sources.base import SourceDisabled

log = logging.getLogger(__name__)

TOP_OPTIONS = 3


@dataclass
class Reading:
    """O que uma checagem do Google Voos trouxe.

    Attributes:
        price: Menor preço da viagem, ou None sem voos.
        airline: Companhia da opção mais barata.
        summary: Resumo da opção mais barata ("TAP · direto").
        options: As melhores opções, da mais barata para a mais cara.
        typical: Faixa de preço normal do Google para a viagem (início, fim).
        price_level: O que o Google diz do preço: "low", "typical" ou "high".
        google_url: A mesma busca no Google Voos.
    """

    price: Decimal | None = None
    airline: str = ""
    summary: str = ""
    options: list[dict] = field(default_factory=list)
    typical: tuple[Decimal, Decimal] | None = None
    price_level: str | None = None
    google_url: str | None = None


def params(flight: Flight) -> dict:
    """Parâmetros da busca do voo no Google Voos.

    Args:
        flight: Voo monitorado.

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
        "gl": "br",
        "hl": "pt-br",
        # 2 = "Menores preços": o preço de cada voo é o da opção de reserva mais barata
        # (agência ou companhia), não o da companhia.
        "sort_by": "2",
        # Sem deep_search a SerpApi lê a lista antes de o Google carregar as agências e
        # devolve o preço da companhia; com ele, a lista é a mesma do navegador (mais lenta,
        # mesma 1 busca da cota).
        "deep_search": "true",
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
    }


def parse(data: dict) -> Reading:
    """Transforma a resposta do Google Voos numa leitura.

    Args:
        data: Resposta da SerpApi ({} quando veio sem resultados).

    Returns:
        A leitura; sem preço quando não há voo com preço.
    """
    items = [
        i for i in data.get("best_flights", []) + data.get("other_flights", []) if i.get("price")
    ]
    items.sort(key=lambda i: i["price"])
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


def fetch(session: Session, flight: Flight) -> Reading:
    """Checa o voo no Google Voos (1 busca da cota).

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
    return parse(serpapi.call(session, params(flight)))
