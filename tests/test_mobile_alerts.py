"""Testes do alerta de preço baixo enviado aos celulares."""

import json
from decimal import Decimal

from app.mobile import alerts, crypto, devices, push
from app.models import MobileDevice
from app.services import monitor
from app.sources.base import ProductData
from helpers import make_offer, make_product

SUB = {"endpoint": "https://fcm.googleapis.com/x", "keys": {"p256dh": "a", "auth": "b"}}


def _phone(session, name="iPhone", subscription=SUB) -> MobileDevice:
    """Pareia um celular de teste.

    Args:
        session: Sessão do banco.
        name: Nome do celular.
        subscription: Assinatura de notificação; None para alertas desligados.

    Returns:
        O aparelho pareado.
    """
    device, _ = devices.start_pairing(session)
    secret = devices.secret_of(device)
    content = crypto.encrypt(secret, {"t": "hello", "name": name, "push": subscription})
    tags = [["d", crypto.channel_tag(secret, "hello")]]
    return devices.accept_hello(
        session, crypto.sign_event(crypto.Keys(), devices.KIND_STORED, tags, content)
    )


class Recorder:
    """Substituto de push.send que registra as chamadas.

    Attributes:
        calls: Chamadas feitas, como (assinatura, conteúdo, chave VAPID).
        result: Resultado devolvido em toda chamada.
    """

    def __init__(self, result=push.Result.sent):
        """Cria o registro.

        Args:
            result: Resultado devolvido em toda chamada.
        """
        self.calls = []
        self.result = result

    def __call__(self, subscription, payload, vapid_pem):
        """Registra a entrega.

        Args:
            subscription: Assinatura do celular.
            payload: Conteúdo da notificação.
            vapid_pem: Chave VAPID do PC.

        Returns:
            O resultado configurado.
        """
        self.calls.append((subscription, payload, vapid_pem))
        return self.result


def test_every_phone_with_alerts_on_gets_the_notification(session):
    """Todo celular com alertas ligados recebe a notificação; os outros, não."""
    _phone(session, "iPhone")
    _phone(session, "Android")
    _phone(session, "Sem alertas", subscription=None)
    send = Recorder()

    alerts.notify_phones(session, "📉 Cooktop", "R$ 90,00 na Kabum", 7, "https://loja/x", send)

    assert len(send.calls) == 2
    subscription, payload, vapid = send.calls[0]
    assert subscription == SUB
    assert payload == {
        "title": "📉 Cooktop",
        "body": "R$ 90,00 na Kabum",
        "product": 7,
        "url": "https://loja/x",
    }
    assert vapid == devices.identity(session).vapid_private


def test_flight_alert_tells_the_phone_which_flight_to_open(session):
    """O alerta de voo diz ao celular qual voo abrir quando a notificação é tocada."""
    _phone(session, "iPhone")
    send = Recorder()

    alerts.notify_phones(session, "✈️ Rio → Salvador", "R$ 900,00", None, "https://g/x", send, 4)

    assert send.calls[0][1]["flight"] == 4
    assert send.calls[0][1]["product"] is None


def test_phone_that_cancelled_alerts_loses_the_subscription(session):
    """Celular que cancelou os alertas perde a assinatura."""
    phone = _phone(session)

    alerts.notify_phones(session, "t", "b", 1, "u", Recorder(push.Result.gone))

    assert session.get(MobileDevice, phone.id).push_subscription is None


def test_push_failure_keeps_the_subscription_for_next_time(session):
    """Falha na entrega mantém a assinatura para a próxima vez."""
    phone = _phone(session)

    alerts.notify_phones(session, "t", "b", 1, "u", Recorder(push.Result.failed))

    assert json.loads(session.get(MobileDevice, phone.id).push_subscription) == SUB


def test_without_phones_nothing_is_sent(session):
    """Sem celular pareado, nada é enviado."""
    send = Recorder()

    alerts.notify_phones(session, "t", "b", 1, "u", send)

    assert send.calls == []


def test_price_drop_alert_also_goes_to_the_phone(session, monkeypatch):
    """O alerta de preço baixo também vai para o celular."""
    product = make_product(session, title="Cooktop", reference_price=Decimal("1000.00"))
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(
        monitor,
        "load_product",
        lambda url, adapter="generic_jsonld": ProductData(
            title="x", url=url, store_domain="kabum.com.br", price_cash=Decimal("900.00")
        ),
    )
    sent = []
    monkeypatch.setattr(alerts, "notify_phones", lambda *a, **k: sent.append(a))

    monitor.check_product(session, product.id, notify=lambda *a: None)

    _, title, body, product_id, url = sent[0]
    assert title == "📉 Cooktop"
    assert "R$ 900,00" in body and "Kabum" in body
    assert (product_id, url) == (product.id, offer.url)


def test_phone_failure_never_blocks_the_pc_alert(session, monkeypatch):
    """Falha ao avisar o celular nunca impede o alerta do PC."""
    product = make_product(session, reference_price=Decimal("1000.00"))
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(
        monitor,
        "load_product",
        lambda url, adapter="generic_jsonld": ProductData(
            title="x", url=url, store_domain="kabum.com.br", price_cash=Decimal("900.00")
        ),
    )

    def boom(*args, **kwargs):
        """Simula a falha ao avisar os celulares.

        Args:
            *args: Ignorados.
            **kwargs: Ignorados.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("sem rede")

    monkeypatch.setattr(alerts, "notify_phones", boom)
    notified = []

    assert monitor.check_product(session, product.id, notify=lambda *a: notified.append(a)) == 1
    assert len(notified) == 1
