"""Ações feitas no celular e atendidas no PC: pausar, comprado, lixeira, restaurar, alerta e loja.

Chegam pela mesma fila dos cadastros (app/mobile/sync.py), então valem também com o PC
desligado: o celular guarda e o PC faz quando ligar. Cada ação faz o mesmo que o botão da
tela do PC. Apagar de vez não existe no celular: não tem volta.
"""

from decimal import Decimal, InvalidOperation

from sqlmodel import Session

from app.models import Flight, FlightStatus, Product, ProductStatus, Store
from app.services import flights, pricing, products
from app.services.products import LimitReachedError

NEWER_PC = (
    "Este PC não reconhece esta ação. Atualize o Price Monitor no PC; o pedido fica guardado "
    "no celular até lá."
)
GONE = {
    "product": "Este produto não existe mais no PC.",
    "flight": "Este voo não existe mais no PC.",
    "store": "Esta loja não existe mais no PC.",
}
STATUS_ACTIONS = ("monitor", "pause", "purchased", "trash", "restore", "threshold")
ACTIONS = {"product": STATUS_ACTIONS, "flight": STATUS_ACTIONS, "store": ("block", "unblock")}
MODELS = {"product": Product, "flight": Flight, "store": Store}
# Gatilho do alerta: o mesmo intervalo das telas do PC.
PRODUCT_PCT = (Decimal("0"), Decimal("90"))  # aberto nas duas pontas
FLIGHT_PCT = (Decimal("0.5"), Decimal("89"))  # fechado nas duas pontas


def _pct(text: object) -> Decimal | None:
    """Lê a porcentagem digitada no celular.

    Args:
        text: Texto da porcentagem (aceita vírgula).

    Returns:
        O valor, ou None se não é número.
    """
    try:
        return Decimal(str(text).replace(",", "."))
    except InvalidOperation:
        return None


def _product(session: Session, product: Product, do: str, pct: object) -> str | None:
    """Faz a ação no produto, como os botões da página do produto.

    Args:
        session: Sessão do banco.
        product: Produto.
        do: Ação.
        pct: Gatilho do alerta, na ação "threshold".

    Returns:
        O motivo da recusa, ou None se deu certo.
    """
    statuses = {
        "monitor": ProductStatus.monitoring,
        "pause": ProductStatus.paused,
        "purchased": ProductStatus.purchased,
        "restore": ProductStatus.paused,
    }
    if do == "trash":
        products.trash(session, product)
    elif do == "threshold":
        value = _pct(pct)
        if value is None or not PRODUCT_PCT[0] < value < PRODUCT_PCT[1]:
            return "O gatilho do alerta precisa ficar entre 0 e 90%."
        product.alert_threshold_pct = value
        session.add(product)
        session.commit()
    else:
        try:
            products.set_status(session, product, statuses[do])
        except LimitReachedError:
            return products.FULL
    return None


def _flight(session: Session, flight: Flight, do: str, pct: object) -> str | None:
    """Faz a ação no voo, como os botões da página do voo.

    Args:
        session: Sessão do banco.
        flight: Voo.
        do: Ação.
        pct: Gatilho do alerta, na ação "threshold".

    Returns:
        O motivo da recusa, ou None se deu certo.
    """
    statuses = {
        "monitor": FlightStatus.monitoring,
        "pause": FlightStatus.paused,
        "purchased": FlightStatus.purchased,
    }
    if do == "trash":
        flights.trash(session, flight)
    elif do == "restore":
        flights.restore(session, flight)
    elif do == "threshold":
        value = _pct(pct)
        if value is None or not FLIGHT_PCT[0] <= value <= FLIGHT_PCT[1]:
            return "O gatilho do alerta do voo precisa ficar entre 0,5 e 89%."
        flight.alert_threshold_pct = value
        session.add(flight)
        session.commit()
    else:
        try:
            flights.set_status(session, flight, statuses[do])
        except LimitReachedError:
            return flights.FULL
        except flights.FlightError:
            return "A data da ida deste voo já passou: ele não volta a ser monitorado."
    return None


def apply(session: Session, item: dict) -> dict:
    """Faz no PC a ação pedida pelo celular.

    Args:
        session: Sessão do banco.
        item: A ação: "target" ("product", "flight" ou "store"), "id", "do" e, no gatilho
            do alerta, "pct".

    Returns:
        {"ok": True, "title"} se deu certo; {"ok": False, "error"} se o PC recusou;
        {"ok": False, "error", "retry": True} se este PC não conhece a ação (o celular guarda
        e tenta de novo depois).
    """
    target, do, item_id = item.get("target"), item.get("do"), item.get("id")
    if do not in ACTIONS.get(target, ()) or type(item_id) is not int:
        return {"ok": False, "error": NEWER_PC, "retry": True}
    row = session.get(MODELS[target], item_id)
    if row is None:
        return {"ok": False, "error": GONE[target]}
    if target == "store":
        pricing.set_store_enabled(session, row, do == "unblock")
        return {"ok": True, "title": row.name}
    if target == "product":
        title, refused = row.title, _product(session, row, do, item.get("pct"))
    else:
        title, refused = flights.title(row), _flight(session, row, do, item.get("pct"))
    if refused:
        return {"ok": False, "error": refused}
    return {"ok": True, "title": title}
