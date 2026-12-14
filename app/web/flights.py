"""Telas da aba Voos: adicionar, lista, página do voo, checar agora, situação e lixeira."""

import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlmodel import Session, col, select

from app.db import get_session
from app.models import Flight, FlightAlert, FlightStatus
from app.services import airports, flights, history
from app.services.products import LimitReachedError
from app.sources import serpapi_flights
from app.web.routes import MESSAGES, _redirect, templates

log = logging.getLogger(__name__)

router = APIRouter()

FULL = MESSAGES["flight_full"]
LEVELS = {"low": "Preço baixo", "typical": "Preço normal", "high": "Preço alto"}
LEVEL_HINTS = {
    "low": "abaixo do normal para estas datas",
    "typical": "dentro do normal para estas datas",
    "high": "acima do normal para estas datas",
}


def _flight_or_404(session: Session, flight_id: int) -> Flight:
    """Busca o voo ou responde 404.

    Args:
        session: Sessão do banco.
        flight_id: Id do voo.

    Returns:
        O voo.

    Raises:
        HTTPException: 404 se o voo não existe.
    """
    flight = session.get(Flight, flight_id)
    if flight is None:
        raise HTTPException(404, "Voo não encontrado")
    return flight


def _deviation(price: Decimal | None, reference: Decimal | None) -> float | None:
    """Quanto o preço está acima (+) ou abaixo (−) do valor médio, em %.

    Args:
        price: Preço.
        reference: Valor médio.

    Returns:
        A diferença em %, ou None sem os dois valores.
    """
    if price is None or not reference:
        return None
    return float((price / reference - 1) * 100)


def _card(session: Session, flight: Flight) -> SimpleNamespace:
    """Dados de um voo para a lista.

    Args:
        session: Sessão do banco.
        flight: Voo.

    Returns:
        O voo com título, pessoas, resumo da opção mais barata e diferença da média.
    """
    quote = flights.latest_quote(session, flight.id)
    return SimpleNamespace(
        flight=flight,
        title=flights.title(flight),
        people=flights.people(flight),
        summary=quote.summary if quote else None,
        deviation=_deviation(flight.last_price, flight.reference_price),
        alert_price=flights.alert_price(flight),
    )


def _list_context(session: Session) -> dict:
    """Voos da aba: monitorados, sem monitorar (pausados e comprados) e encerrados.

    Args:
        session: Sessão do banco.

    Returns:
        {"active", "inactive", "ended"}: listas de cards.
    """
    rows = session.exec(
        select(Flight)
        .where(Flight.status != FlightStatus.trashed)
        .order_by(col(Flight.outbound_date), col(Flight.id))
    ).all()
    cards = [_card(session, f) for f in rows]
    by_status = {
        "active": [FlightStatus.monitoring],
        "inactive": [FlightStatus.paused, FlightStatus.purchased],
        "ended": [FlightStatus.ended],
    }
    return {key: [c for c in cards if c.flight.status in s] for key, s in by_status.items()}


@router.get("/voos")
def flights_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """Aba Voos: formulário para monitorar um voo e a lista de voos.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    context = _list_context(session) | {"today": date.today().isoformat()}
    return templates.TemplateResponse(request, "flights.html", context)


@router.get("/voos/aeroportos", response_class=HTMLResponse)
def airport_options(
    request: Request, q: str = "", origin: str = "", destination: str = ""
) -> Response:
    """Sugestões de aeroporto para o que foi digitado (as opções da lista do campo).

    O campo manda o próprio nome (origin ou destination); q serve para qualquer um.

    Args:
        request: Requisição atual.
        q: Texto digitado.
        origin: Texto do campo de origem.
        destination: Texto do campo de destino.

    Returns:
        As opções do datalist.
    """
    places = airports.search(q or origin or destination)
    return templates.TemplateResponse(request, "partials/airport_options.html", {"places": places})


def _date(text: str, what: str) -> date:
    """Lê a data do formulário (AAAA-MM-DD).

    Args:
        text: Data do campo.
        what: "ida" ou "volta", para a mensagem.

    Returns:
        A data.

    Raises:
        flights.FlightError: Campo vazio ou data inválida.
    """
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise flights.FlightError(f"Escolha a data da {what}.") from exc


@router.post("/voos")
def add_flight(
    request: Request,
    origin: str = Form(""),
    destination: str = Form(""),
    trip: str = Form("round"),
    outbound: str = Form(""),
    return_date: str = Form(""),
    adults: int = Form(1),
    children: int = Form(0),
    infants: int = Form(0),
    nonstop: bool = Form(False),
    session: Session = Depends(get_session),
) -> Response:
    """Salva o voo e já faz a 1ª checagem no Google Voos (1 busca).

    Args:
        request: Requisição atual.
        origin: Campo de origem.
        destination: Campo de destino.
        trip: "round" (ida e volta) ou "oneway" (só ida).
        outbound: Dia da ida (AAAA-MM-DD).
        return_date: Dia da volta (AAAA-MM-DD); ignorado em só ida.
        adults: Adultos.
        children: Crianças.
        infants: Bebês no colo.
        nonstop: Só voo direto (caixa marcada).
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo, ou o aviso do erro no formulário.
    """
    try:
        going = _date(outbound, "ida")
        back = _date(return_date, "volta") if trip != "oneway" else None
        flight = flights.create(
            session, origin, destination, going, back, adults, children, infants, nonstop
        )
    except flights.FlightError as exc:
        return templates.TemplateResponse(
            request, "partials/flight_error.html", {"error": str(exc)}
        )
    except LimitReachedError:
        return templates.TemplateResponse(request, "partials/flight_error.html", {"error": FULL})
    flights.check(session, flight)
    return _redirect(request, f"/voos/{flight.id}?msg=flight_created")


@router.get("/voos/{flight_id}")
def flight_page(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Página do voo: números, lojas (ou opções) de hoje, alertas e histórico.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    flight = _flight_or_404(session, flight_id)
    quote = flights.latest_quote(session, flight.id)
    days = flights.daily_history(session, flight)
    points = [SimpleNamespace(day=d.day, prices={0: d.price}, reference=d.reference) for d in days]
    best = SimpleNamespace(id=0)
    label = "Menor preço do dia"
    extra = [
        {"key": f"s{i}", "name": name, "values": [prices.get(d.day) for d in days]}
        for i, (name, prices) in enumerate(
            list(flights.store_history(session, flight).items())[: history.STORE_LINES], start=1
        )
    ]
    charts = [history.chart(points, best, label, size) for size in ("wide", "narrow")]
    store_charts = (
        [
            history.chart(points, best, label, size, extra=extra, best_line=False)
            for size in ("wide", "narrow")
        ]
        if extra
        else []
    )
    alerts = session.exec(
        select(FlightAlert)
        .where(FlightAlert.flight_id == flight.id)
        .order_by(col(FlightAlert.sent_at).desc())
        .limit(10)
    ).all()
    reference = flight.reference_price
    saved = flights.options(quote)
    stores = (saved[0].get("sellers") or []) if saved else []
    context = {
        "flight": flight,
        "card": _card(session, flight),
        "quote": quote,
        "options": [o | {"deviation": _deviation(Decimal(o["price"]), reference)} for o in saved],
        "sellers": [s | {"deviation": _deviation(Decimal(s["price"]), reference)} for s in stores],
        # buscou as lojas e não veio nenhuma (checagens antigas nem têm a chave)
        "no_sellers": bool(saved) and "sellers" in saved[0] and not stores,
        "charts": [c for c in charts if c],
        "store_charts": [c for c in store_charts if c],
        "lowest": min(days, key=lambda d: d.price) if days else None,
        "highest": max(days, key=lambda d: d.price) if days else None,
        "alerts": alerts,
        "level": LEVELS.get(flight.price_level or ""),
        "level_hint": LEVEL_HINTS.get(flight.price_level or ""),
        "days_left": flights.days_left(flight),
    }
    return templates.TemplateResponse(request, "flight.html", context)


@router.post("/voos/{flight_id}/check")
def check_now(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Checa o voo agora (até 3 buscas; repetida em menos de 1 h vem do cache da SerpApi).

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo.
    """
    flight = _flight_or_404(session, flight_id)
    flights.check(session, flight)
    return _redirect(request, f"/voos/{flight_id}?msg=flight_checked")


@router.post("/voos/{flight_id}/check-fresh")
def check_fresh(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Só na versão de teste: checa o voo ignorando o cache da SerpApi (sempre gasta busca).

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo.
    """
    flight = _flight_or_404(session, flight_id)
    token = serpapi_flights.FRESH.set(True)
    try:
        flights.check(session, flight)
    finally:
        serpapi_flights.FRESH.reset(token)
    return _redirect(request, f"/voos/{flight_id}?msg=flight_checked")


@router.post("/voos/{flight_id}/status")
def change_status(
    flight_id: int,
    request: Request,
    status: FlightStatus = Form(...),
    session: Session = Depends(get_session),
) -> Response:
    """Monitora, pausa ou marca o voo como comprado.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        status: Situação nova.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo, com o aviso.

    Raises:
        HTTPException: 404 se o voo não existe; 400 para lixeira ou encerrado.
    """
    flight = _flight_or_404(session, flight_id)
    if status in (FlightStatus.trashed, FlightStatus.ended):
        raise HTTPException(400, "Para a lixeira, use o botão da lixeira.")
    try:
        flights.set_status(session, flight, status)
        msg = f"flight_{status.value}"
    except LimitReachedError:
        msg = "flight_full"
    except flights.FlightError:
        msg = "flight_past"
    return _redirect(request, f"/voos/{flight_id}?msg={msg}")


@router.post("/voos/{flight_id}/threshold")
def change_threshold(
    flight_id: int,
    request: Request,
    pct: str = Form(...),
    session: Session = Depends(get_session),
) -> Response:
    """Muda quanto abaixo do valor médio o preço precisa ficar para alertar.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        pct: Porcentagem (0,5 a 89).
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo.

    Raises:
        HTTPException: 400 para valor fora de 0,5 a 89.
    """
    flight = _flight_or_404(session, flight_id)
    try:
        value = Decimal(pct.replace(",", "."))
    except InvalidOperation as exc:
        raise HTTPException(400, "Porcentagem inválida") from exc
    if not Decimal("0.5") <= value <= Decimal("89"):
        raise HTTPException(400, "Use de 0,5% a 89%")
    flight.alert_threshold_pct = value
    session.add(flight)
    session.commit()
    return _redirect(request, f"/voos/{flight_id}?msg=flight_threshold")


@router.post("/voos/{flight_id}/trash")
def trash_flight(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Manda o voo para a lixeira.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a aba Voos.
    """
    flights.trash(session, _flight_or_404(session, flight_id))
    return _redirect(request, "/voos?msg=flight_trashed")


@router.post("/voos/{flight_id}/restore")
def restore_flight(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Tira o voo da lixeira, pausado.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a página do voo.
    """
    flights.restore(session, _flight_or_404(session, flight_id))
    return _redirect(request, f"/voos/{flight_id}?msg=flight_restored")


@router.post("/voos/{flight_id}/delete")
def delete_flight(
    flight_id: int, request: Request, session: Session = Depends(get_session)
) -> Response:
    """Apaga o voo de vez, com o histórico e os alertas.

    Args:
        flight_id: Id do voo.
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O redirecionamento para a Lixeira.
    """
    _flight_or_404(session, flight_id)
    flights.purge(session, flight_id)
    return _redirect(request, "/trash?msg=flight_deleted")
