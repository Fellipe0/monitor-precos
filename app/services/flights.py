"""Voos monitorados: cadastro, checagem diária no Google Voos, valor médio, alertas e lixeira.

A mesma ideia dos produtos: cada dia vale um ponto (o menor preço daquele dia), o valor médio
é a média desses dias com a faixa de preço normal do Google entrando como o primeiro dia, e o
alerta sai quando o preço fica X% abaixo do valor médio. Cada voo monitorado é checado uma vez
por dia (até 3 buscas da SerpApi: a lista, a volta mais barata e as lojas) e ocupa
SLOTS_PER_FLIGHT vagas de produto.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlmodel import Session, col, delete, select

from app import db
from app.mobile import alerts
from app.models import Flight, FlightAlert, FlightQuote, FlightStatus, utcnow
from app.money import CENTS, brl
from app.services import airports, notifier, products
from app.services.products import SLOTS_PER_FLIGHT, LimitReachedError
from app.sources import maxmilhas, serpapi, serpapi_flights
from app.sources.base import SourceDisabled
from app.sources.serpapi import QuotaExceededError

log = logging.getLogger(__name__)

CHECK_EVERY = timedelta(hours=24)
REPEAT_AFTER = timedelta(hours=24)
# Busca vazia tenta de novo uma vez, passada 1 h do cache da SerpApi (a repetida vem dele).
RETRY_EMPTY_AFTER = timedelta(hours=2)
MAX_PEOPLE = 9
# O Google Voos mostra voos até uns 11 meses à frente.
MAX_DAYS_AHEAD = 330
TRASH_DAYS = products.TRASH_DAYS
NO_FLIGHTS = (
    "O Google Voos não mostrou voos nesta checagem (acontece às vezes); "
    "o preço guardado continua e o app tenta de novo na próxima."
)
FULL = (
    f"Não cabem as {SLOTS_PER_FLIGHT} vagas do voo. Pause um produto ou voo, ou adicione outra "
    "chave da SerpApi."
)

# Aviso no PC: (voo, opção, preço, valor médio, % abaixo, link do Google Voos).
Notify = Callable[[str, str, Decimal, Decimal, Decimal, str], None]


class FlightError(ValueError):
    """Voo que o Google Voos não consegue buscar. A mensagem vai para a tela."""


@dataclass
class Day:
    """Um dia do histórico do voo (datas em UTC).

    Attributes:
        day: Data.
        price: Menor preço do dia.
        reference: Valor médio acumulado até ali.
    """

    day: date
    price: Decimal
    reference: Decimal


def title(flight: Flight) -> str:
    """Nome do voo na tela: "São Paulo ⇄ Lisboa" (ida e volta) ou "Rio → Salvador".

    Args:
        flight: Voo.

    Returns:
        As cidades com a seta.
    """
    arrow = "⇄" if flight.return_date is not None else "→"
    return f"{flight.origin_name} {arrow} {flight.destination_name}"


def _plural(count: int, one: str, many: str) -> str:
    """Quantidade com a palavra no singular ou no plural.

    Args:
        count: Quantidade.
        one: Palavra no singular.
        many: Palavra no plural.

    Returns:
        "1 adulto", "2 adultos".
    """
    return f"{count} {one if count == 1 else many}"


def people(flight: Flight) -> str:
    """Quem vai, em português: "2 adultos, 1 criança".

    Args:
        flight: Voo.

    Returns:
        O texto, sem as quantidades zeradas.
    """
    parts = [_plural(flight.adults, "adulto", "adultos")]
    if flight.children:
        parts.append(_plural(flight.children, "criança", "crianças"))
    if flight.infants:
        parts.append(_plural(flight.infants, "bebê", "bebês"))
    return ", ".join(parts)


def _validate(
    outbound: date, return_date: date | None, adults: int, children: int, infants: int, today: date
) -> None:
    """Confere as datas e as pessoas.

    Args:
        outbound: Dia da ida.
        return_date: Dia da volta, ou None (só ida).
        adults: Adultos.
        children: Crianças.
        infants: Bebês no colo.
        today: Hoje.

    Raises:
        FlightError: Algo que o Google Voos não busca.
    """
    if outbound < today:
        raise FlightError("A data da ida já passou.")
    if (outbound - today).days > MAX_DAYS_AHEAD:
        raise FlightError("O Google Voos só mostra voos até 11 meses à frente.")
    if return_date is not None and return_date < outbound:
        raise FlightError("A volta é antes da ida.")
    if adults < 1:
        raise FlightError("Precisa de pelo menos 1 adulto.")
    if infants > adults:
        raise FlightError("Cada bebê de colo precisa de um adulto.")
    if min(children, infants) < 0 or adults + children + infants > MAX_PEOPLE:
        raise FlightError("No máximo 9 pessoas por busca.")


def create(
    session: Session,
    origin: str,
    destination: str,
    outbound: date,
    return_date: date | None,
    adults: int = 1,
    children: int = 0,
    infants: int = 0,
    nonstop: bool = False,
    today: date | None = None,
) -> Flight:
    """Cadastra um voo para monitorar.

    Args:
        session: Sessão do banco.
        origin: Campo de origem (sugestão escolhida, código ou nome da cidade).
        destination: Campo de destino.
        outbound: Dia da ida.
        return_date: Dia da volta, ou None (só ida).
        adults: Adultos (12 anos ou mais).
        children: Crianças (2 a 11 anos).
        infants: Bebês no colo (menos de 2 anos).
        nonstop: Só voo direto.
        today: Hoje; padrão: hoje (UTC).

    Returns:
        O voo salvo.

    Raises:
        FlightError: Aeroporto desconhecido, datas ou pessoas que não dá para buscar.
        LimitReachedError: Não cabem as vagas do voo.
    """
    start = airports.resolve(origin)
    if start is None:
        raise FlightError("Não achei o aeroporto de origem. Digite a cidade e escolha da lista.")
    end = airports.resolve(destination)
    if end is None:
        raise FlightError("Não achei o aeroporto de destino. Digite a cidade e escolha da lista.")
    if set(start.codes) & set(end.codes):
        raise FlightError("Origem e destino são o mesmo lugar.")
    _validate(outbound, return_date, adults, children, infants, today or utcnow().date())
    if not products.has_room(session, SLOTS_PER_FLIGHT):
        raise LimitReachedError
    flight = Flight(
        origin=",".join(start.codes), origin_name=start.name,
        destination=",".join(end.codes), destination_name=end.name,
        outbound_date=outbound, return_date=return_date, adults=adults, children=children,
        infants=infants, nonstop=nonstop,
    )  # fmt: skip
    session.add(flight)
    session.commit()
    log.info("Voo adicionado: %s em %s", title(flight), outbound)
    return flight


def _phone_date(text: object, what: str) -> date:
    """Lê a data que veio do celular (AAAA-MM-DD).

    Args:
        text: Data enviada.
        what: "ida" ou "volta", para a mensagem.

    Returns:
        A data.

    Raises:
        FlightError: Data vazia ou inválida.
    """
    try:
        return date.fromisoformat(str(text or "").strip())
    except ValueError as exc:
        raise FlightError(f"Escolha a data da {what}.") from exc


def _same(session: Session, flight: Flight) -> Flight | None:
    """Voo já cadastrado (fora da lixeira) com a mesma rota, datas, pessoas e "só direto".

    Args:
        session: Sessão do banco.
        flight: Voo recém-montado, ainda não salvo.

    Returns:
        O voo igual, ou None.
    """
    return session.exec(
        select(Flight).where(
            Flight.origin == flight.origin, Flight.destination == flight.destination,
            Flight.outbound_date == flight.outbound_date, Flight.return_date == flight.return_date,
            Flight.adults == flight.adults, Flight.children == flight.children,
            Flight.infants == flight.infants, Flight.nonstop == flight.nonstop,
            col(Flight.status) != FlightStatus.trashed,
        )
    ).first()  # fmt: skip


def add_from_phone(session: Session, item: dict, today: date | None = None) -> dict:
    """Cadastra o voo que veio da fila do celular, ou diz por que não deu.

    Faz o que o formulário do PC faz. O mesmo voo mandado de novo não vira outro: a
    resposta diz "already".

    Args:
        session: Sessão do banco.
        item: Campos do celular: origin, destination, outbound, return_date (vazio = só
            ida), adults, children, infants, nonstop.
        today: Hoje; padrão: hoje (UTC).

    Returns:
        A resposta para o celular: ok, id, title, error, already.
    """
    try:
        outbound = _phone_date(item.get("outbound"), "ida")
        back = item.get("return_date")
        return_date = _phone_date(back, "volta") if back else None
        try:
            people = [
                int(item.get(k, d)) for k, d in (("adults", 1), ("children", 0), ("infants", 0))
            ]
        except (TypeError, ValueError) as exc:
            raise FlightError("Número de pessoas inválido.") from exc
        fields = {
            "origin": str(item.get("origin") or ""),
            "destination": str(item.get("destination") or ""),
            "outbound": outbound, "return_date": return_date, "adults": people[0],
            "children": people[1], "infants": people[2], "nonstop": bool(item.get("nonstop")),
        }  # fmt: skip
        found = _same(session, _draft(**fields))
        if found is not None:
            return {
                "ok": True,
                "id": found.id,
                "title": title(found),
                "error": None,
                "already": True,
            }
        flight = create(session, **fields, today=today)
    except FlightError as exc:
        return {"ok": False, "id": None, "title": None, "error": str(exc), "already": False}
    except LimitReachedError:
        return {"ok": False, "id": None, "title": None, "error": FULL, "already": False}
    log.info("Voo adicionado pelo celular: %s", title(flight))
    return {"ok": True, "id": flight.id, "title": title(flight), "error": None, "already": False}


def _draft(
    origin: str,
    destination: str,
    outbound: date,
    return_date: date | None,
    adults: int,
    children: int,
    infants: int,
    nonstop: bool,
) -> Flight:
    """Voo montado sem salvar, para comparar com os já cadastrados.

    Args:
        origin: Campo de origem.
        destination: Campo de destino.
        outbound: Dia da ida.
        return_date: Dia da volta, ou None.
        adults: Adultos.
        children: Crianças.
        infants: Bebês no colo.
        nonstop: Só voo direto.

    Returns:
        O voo com os códigos dos aeroportos (vazios se a cidade não existe).
    """
    start, end = airports.resolve(origin), airports.resolve(destination)
    return Flight(
        origin=",".join(start.codes) if start else "", origin_name="",
        destination=",".join(end.codes) if end else "", destination_name="",
        outbound_date=outbound, return_date=return_date, adults=adults, children=children,
        infants=infants, nonstop=nonstop,
    )  # fmt: skip


def daily_history(session: Session, flight: Flight) -> list[Day]:
    """Histórico dia a dia: o menor preço de cada dia e o valor médio acumulado.

    A faixa normal do Google entra como o primeiro dia, como nos produtos.

    Args:
        session: Sessão do banco.
        flight: Voo.

    Returns:
        Os dias com checagem, do mais antigo ao mais novo.
    """
    quotes = session.exec(
        select(FlightQuote)
        .where(FlightQuote.flight_id == flight.id)
        .order_by(col(FlightQuote.captured_at))
    ).all()
    lowest: dict[date, Decimal] = {}
    for quote in quotes:
        day = quote.captured_at.date()
        lowest[day] = min(quote.price, lowest.get(day, quote.price))
    total, count = Decimal(0), 0
    if flight.typical_price_low is not None and flight.typical_price_high is not None:
        total, count = (flight.typical_price_low + flight.typical_price_high) / 2, 1
    days = []
    for day in sorted(lowest):
        total, count = total + lowest[day], count + 1
        days.append(Day(day, lowest[day], (total / count).quantize(CENTS)))
    return days


def store_history(session: Session, flight: Flight) -> dict[str, dict[date, Decimal]]:
    """Preço de cada loja que vendeu o voo, dia a dia (o menor do dia), das checagens guardadas.

    Args:
        session: Sessão do banco.
        flight: Voo.

    Returns:
        Loja → {dia: preço}, as lojas da mais barata para a mais cara na última checagem com
        lojas (as que sumiram depois vêm no fim).
    """
    quotes = session.exec(
        select(FlightQuote)
        .where(FlightQuote.flight_id == flight.id)
        .order_by(col(FlightQuote.captured_at))
    ).all()
    stores: dict[str, dict[date, Decimal]] = {}
    latest: list[str] = []
    for quote in quotes:
        saved = options(quote)
        sellers = (saved[0].get("sellers") or []) if saved else []
        if not sellers:
            continue
        day = quote.captured_at.date()
        for seller in sellers:
            price, days = Decimal(seller["price"]), stores.setdefault(seller["name"], {})
            days[day] = min(price, days.get(day, price))
        latest = [s["name"] for s in sorted(sellers, key=lambda s: Decimal(s["price"]))]
    order = latest + [name for name in stores if name not in latest]
    return {name: stores[name] for name in order}


def update_reference(session: Session, flight: Flight) -> Decimal | None:
    """Recalcula e grava o valor médio do voo.

    Args:
        session: Sessão do banco.
        flight: Voo.

    Returns:
        O valor médio novo, ou None sem preço nenhum.
    """
    days = daily_history(session, flight)
    if days:
        flight.reference_price = days[-1].reference
    elif flight.typical_price_low is not None and flight.typical_price_high is not None:
        flight.reference_price = (
            (flight.typical_price_low + flight.typical_price_high) / 2
        ).quantize(CENTS)
    flight.reference_updated_at = utcnow()
    session.add(flight)
    session.commit()
    return flight.reference_price


def _last_alert(session: Session, flight_id: int) -> FlightAlert | None:
    """Último alerta do voo.

    Args:
        session: Sessão do banco.
        flight_id: Id do voo.

    Returns:
        O alerta mais recente, ou None.
    """
    return session.exec(
        select(FlightAlert)
        .where(FlightAlert.flight_id == flight_id)
        .order_by(col(FlightAlert.sent_at).desc())
    ).first()


def should_alert(
    flight: Flight, price: Decimal, now: datetime, last_alert: FlightAlert | None
) -> bool:
    """Diz se o preço merece alerta: pelo menos o gatilho abaixo do valor médio.

    O mesmo voo só alerta de novo em 24 h se o preço cair mais.

    Args:
        flight: Voo.
        price: Menor preço de agora.
        now: Momento da checagem.
        last_alert: Último alerta do voo, se houver.

    Returns:
        True se deve alertar.
    """
    if flight.status != FlightStatus.monitoring or flight.reference_price is None:
        return False
    limit = flight.reference_price * (1 - flight.alert_threshold_pct / Decimal(100))
    if price > limit:
        return False
    if last_alert is not None and last_alert.sent_at > now - REPEAT_AFTER:
        return price < last_alert.price
    return True


def _send_alert(
    session: Session,
    flight: Flight,
    reading: serpapi_flights.Reading,
    now: datetime,
    notify: Notify,
) -> int:
    """Registra e manda o alerta, se o preço merece.

    Compara com o valor médio de ANTES desta checagem, como nos produtos.

    Args:
        session: Sessão do banco.
        flight: Voo.
        reading: Leitura do Google Voos.
        now: Momento da checagem.
        notify: Função que mostra a notificação no PC.

    Returns:
        1 se alertou, 0 se não.
    """
    if not should_alert(flight, reading.price, now, _last_alert(session, flight.id)):
        return 0
    reference = flight.reference_price
    alert = FlightAlert(flight_id=flight.id, price=reading.price, reference_price=reference,
                        summary=reading.summary, sent_at=now)  # fmt: skip
    session.add(alert)
    session.commit()
    pct_below = ((reference - reading.price) / reference * 100).quantize(Decimal("0.1"))
    url = flight.google_flights_url or "https://www.google.com/travel/flights"
    try:
        notify(title(flight), reading.summary, reading.price, reference, pct_below, url)
    except Exception:
        log.exception("Falha ao avisar do alerta de voo %s", alert.id)
    try:  # celulares: abre a lista, porque o voo não tem página de produto lá
        heading, body = notifier.format_message(
            title(flight), reading.summary, reading.price, reference, pct_below
        )
        alerts.notify_phones(
            session, heading.replace("📉", "✈️"), body, None, url, flight_id=flight.id
        )
    except Exception:
        log.exception("Falha ao avisar os celulares do alerta de voo %s", alert.id)
    return 1


def _notify_pc(
    name: str, summary: str, price: Decimal, reference: Decimal, pct_below: Decimal, url: str
) -> None:
    """Aviso de voo barato no PC, com o botão "Abrir no Google Voos".

    Args:
        name: Nome do voo.
        summary: Opção que ficou barata.
        price: Preço.
        reference: Valor médio.
        pct_below: Quanto abaixo do valor médio, em %.
        url: A busca no Google Voos.
    """
    notifier.notify(name, summary, price, reference, pct_below, url, button="Abrir no Google Voos")


def check(
    session: Session, flight: Flight, notify: Notify | None = None, now: datetime | None = None
) -> int:
    """Checa o voo no Google Voos (até 3 buscas) e na MaxMilhas, guarda o preço e alerta.

    Sem chave ou sem cota, o voo fica com o aviso e tenta de novo na próxima hora; outro
    erro conta como checado (tenta de novo amanhã). Busca sem voo com preço tenta de novo
    uma vez em 2 h (RETRY_EMPTY_AFTER) e, se vier vazia de novo, só amanhã.

    Args:
        session: Sessão do banco.
        flight: Voo.
        notify: Função que mostra a notificação no PC; padrão: aviso do sistema.
        now: Momento da checagem; padrão: agora.

    Returns:
        Quantos alertas disparou (0 ou 1).
    """
    notify = notify or _notify_pc
    now = now or utcnow()
    try:
        return _check(session, flight, notify, now)
    finally:
        # busca repetida em menos de 1 h vem do cache da SerpApi e não gasta: o contador
        # local conta todas, então acerta com o uso real da conta (account.json é de graça)
        serpapi.sync_usage(session)


def _check(session: Session, flight: Flight, notify: Notify, now: datetime) -> int:
    """Faz a checagem do voo (ver check()).

    Args:
        session: Sessão do banco.
        flight: Voo.
        notify: Função que mostra a notificação no PC.
        now: Momento da checagem.

    Returns:
        Quantos alertas disparou (0 ou 1).
    """
    try:
        reading = serpapi_flights.fetch(session, flight)
    except (SourceDisabled, QuotaExceededError) as exc:
        flight.last_error = str(exc)
        session.add(flight)
        session.commit()
        return 0
    except Exception as exc:  # SerpApi fora do ar, resposta estranha: fica no voo
        log.warning("Checagem do voo %s falhou: %s", flight.id, exc)
        flight.last_error = str(exc)[:500] or exc.__class__.__name__
        flight.last_checked_at = now
        session.add(flight)
        session.commit()
        return 0
    maxmilhas.add_to(reading, flight)  # mais uma loja, ou o voo que o Google não mostrou
    flight.last_checked_at = now
    if reading.google_url:
        flight.google_flights_url = reading.google_url
    if reading.typical is not None:
        flight.typical_price_low, flight.typical_price_high = reading.typical
    flight.price_level = reading.price_level
    retried, flight.retry_at = flight.retry_at is not None, None
    if reading.price is None:
        flight.last_error = NO_FLIGHTS
        if not retried:  # a 1ª vazia ganha uma tentativa extra; a extra vazia fica para amanhã
            flight.retry_at = now + RETRY_EMPTY_AFTER
        session.add(flight)
        session.commit()
        return 0
    if flight.reference_price is None:  # 1ª checagem: a faixa do Google já é o ponto de partida
        update_reference(session, flight)
    flight.last_price, flight.last_error = reading.price, None
    session.add(flight)
    options = json.dumps(reading.options, ensure_ascii=False)
    session.add(
        FlightQuote(flight_id=flight.id, price=reading.price, airline=reading.airline,
                    summary=reading.summary, options=options,
                    price_level=reading.price_level, captured_at=now)
    )  # fmt: skip
    session.commit()
    sent = _send_alert(session, flight, reading, now, notify)
    update_reference(session, flight)
    return sent


def due(session: Session, now: datetime | None = None) -> list[Flight]:
    """Voos monitorados a checar: 1 dia sem checagem, nunca checados ou com nova tentativa na hora.

    Args:
        session: Sessão do banco.
        now: Agora; padrão: agora.

    Returns:
        Os voos a checar.
    """
    now = now or utcnow()
    limit = now - CHECK_EVERY
    return list(
        session.exec(
            select(Flight).where(
                Flight.status == FlightStatus.monitoring,
                (col(Flight.last_checked_at).is_(None))
                | (col(Flight.last_checked_at) <= limit)
                | (col(Flight.retry_at) <= now),
            )
        ).all()
    )


def end_past(session: Session, today: date | None = None) -> int:
    """Encerra os voos cuja data de ida já passou.

    Args:
        session: Sessão do banco.
        today: Hoje; padrão: hoje (UTC).

    Returns:
        Quantos voos foram encerrados.
    """
    today = today or utcnow().date()
    gone = session.exec(
        select(Flight).where(
            col(Flight.status).in_([FlightStatus.monitoring, FlightStatus.paused]),
            col(Flight.outbound_date) < today,
        )
    ).all()
    for flight in gone:
        flight.status = FlightStatus.ended
        session.add(flight)
    session.commit()
    return len(gone)


def check_due(notify: Notify | None = None) -> int:
    """Tarefa do agendador: encerra os vencidos e checa os voos que estão na hora.

    Args:
        notify: Função que mostra a notificação no PC; padrão: aviso do sistema.

    Returns:
        Quantos voos foram checados.
    """
    with db.new_session() as session:
        now = utcnow()
        end_past(session, now.date())
        flights = due(session, now)
        for flight in flights:
            check(session, flight, notify=notify, now=now)
    return len(flights)


def set_status(
    session: Session, flight: Flight, status: FlightStatus, today: date | None = None
) -> None:
    """Monitora, pausa ou marca como comprado (também tira da lixeira).

    Args:
        session: Sessão do banco.
        flight: Voo.
        status: Situação nova.
        today: Hoje; padrão: hoje (UTC).

    Raises:
        ValueError: Pediu "trashed" ou "ended" (use trash(); encerrar é automático).
        FlightError: Voltar a monitorar um voo cuja ida já passou.
        LimitReachedError: Voltar a monitorar sem as vagas do voo livres.
    """
    if status in (FlightStatus.trashed, FlightStatus.ended):
        raise ValueError("use trash(); encerrar é automático")
    if status == FlightStatus.monitoring and flight.status != FlightStatus.monitoring:
        if flight.outbound_date < (today or utcnow().date()):
            raise FlightError("A data da ida já passou.")
        if not products.has_room(session, SLOTS_PER_FLIGHT):
            raise LimitReachedError
    flight.status = status
    flight.purchased_at = utcnow() if status == FlightStatus.purchased else None
    flight.trashed_at = None
    session.add(flight)
    session.commit()


def trash(session: Session, flight: Flight) -> None:
    """Manda o voo para a lixeira.

    Args:
        session: Sessão do banco.
        flight: Voo.
    """
    flight.status = FlightStatus.trashed
    flight.trashed_at = utcnow()
    session.add(flight)
    session.commit()


def restore(session: Session, flight: Flight) -> None:
    """Tira o voo da lixeira, pausado (voltar a monitorar é escolha da pessoa).

    Args:
        session: Sessão do banco.
        flight: Voo.
    """
    flight.status = FlightStatus.paused
    flight.trashed_at = None
    session.add(flight)
    session.commit()


def days_left(flight: Flight, now: datetime | None = None) -> int:
    """Dias até a lixeira apagar o voo de vez.

    Args:
        flight: Voo.
        now: Momento de referência; padrão: agora.

    Returns:
        Os dias que faltam (nunca negativo).
    """
    if flight.trashed_at is None:
        return TRASH_DAYS
    return max(0, TRASH_DAYS - ((now or utcnow()) - flight.trashed_at).days)


def purge(session: Session, flight_id: int) -> None:
    """Apaga o voo com as checagens e os alertas. Não tem volta.

    Args:
        session: Sessão do banco.
        flight_id: Id do voo.
    """
    session.exec(delete(FlightAlert).where(col(FlightAlert.flight_id) == flight_id))
    session.exec(delete(FlightQuote).where(col(FlightQuote.flight_id) == flight_id))
    session.exec(delete(Flight).where(col(Flight.id) == flight_id))
    session.commit()


def purge_expired(session: Session, now: datetime | None = None) -> int:
    """Apaga de vez os voos que estão na lixeira há 30 dias ou mais.

    Args:
        session: Sessão do banco.
        now: Momento de referência; padrão: agora.

    Returns:
        Quantos voos foram apagados.
    """
    limit = (now or utcnow()) - timedelta(days=TRASH_DAYS)
    ids = session.exec(
        select(Flight.id).where(
            Flight.status == FlightStatus.trashed, col(Flight.trashed_at) <= limit
        )
    ).all()
    for flight_id in ids:
        purge(session, flight_id)
    return len(ids)


def options(quote: FlightQuote | None) -> list[dict]:
    """As melhores opções guardadas na checagem.

    Args:
        quote: Checagem, ou None.

    Returns:
        As opções (companhia, voos, horários, rota, duração, paradas, resumo, preço).
    """
    return json.loads(quote.options) if quote is not None else []


def latest_quote(session: Session, flight_id: int) -> FlightQuote | None:
    """Checagem mais recente do voo.

    Args:
        session: Sessão do banco.
        flight_id: Id do voo.

    Returns:
        A checagem, ou None.
    """
    return session.exec(
        select(FlightQuote)
        .where(FlightQuote.flight_id == flight_id)
        .order_by(col(FlightQuote.captured_at).desc(), col(FlightQuote.id).desc())
    ).first()


def money_hint(flight: Flight) -> str:
    """Valor do alerta em texto ("alerta em R$ 7.932,50"), ou vazio sem valor médio.

    Args:
        flight: Voo.

    Returns:
        O texto.
    """
    if flight.reference_price is None:
        return ""
    return "alerta em " + brl(alert_price(flight))


def alert_price(flight: Flight) -> Decimal | None:
    """Preço a partir do qual o voo alerta.

    Args:
        flight: Voo.

    Returns:
        O valor médio menos o gatilho, ou None sem valor médio.
    """
    if flight.reference_price is None:
        return None
    return (flight.reference_price * (1 - flight.alert_threshold_pct / Decimal(100))).quantize(
        CENTS
    )
