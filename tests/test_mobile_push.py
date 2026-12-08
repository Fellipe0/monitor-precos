"""Testes da notificação Web Push enviada do PC ao celular."""

import base64
import json
import os

import http_ece
import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.mobile import devices, push


def _b64(data: bytes) -> str:
    """Codifica em base64 para URL, sem o "=" do fim.

    Args:
        data: Bytes a codificar.

    Returns:
        O texto em base64url.
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture
def phone():
    """O que o navegador do celular gera ao assinar as notificações.

    Returns:
        {"key": chave privada do celular, "auth": segredo, "subscription": assinatura}.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    point = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    subscription = {
        "endpoint": "https://web.push.apple.com/QGk3abc",
        "keys": {"p256dh": _b64(point), "auth": _b64(auth)},
    }
    return {"key": key, "auth": auth, "subscription": subscription}


def _client(handler) -> httpx.Client:
    """Cliente HTTP que responde com o `handler` dado.

    Args:
        handler: Função que recebe a requisição e devolve a resposta.

    Returns:
        O cliente.
    """
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_alert_reaches_the_push_service_encrypted_for_that_phone(session, phone):
    """O alerta chega ao serviço de push cifrado para aquele celular."""
    me = devices.identity(session)
    sent = {}

    def handler(request):
        """Guarda a requisição e aceita.

        Args:
            request: Requisição feita.

        Returns:
            Resposta 201.
        """
        sent["request"] = request
        return httpx.Response(201)

    ok = push.send(
        phone["subscription"],
        {"title": "Preço baixo", "body": "R$ 90,00", "product": 3},
        me.vapid_private,
        client=_client(handler),
    )

    assert ok is push.Result.sent
    request = sent["request"]
    assert str(request.url) == phone["subscription"]["endpoint"]
    assert request.headers["content-encoding"] == "aes128gcm"
    assert int(request.headers["ttl"]) > 0
    plain = http_ece.decrypt(
        request.content, private_key=phone["key"], auth_secret=phone["auth"], version="aes128gcm"
    )
    assert json.loads(plain) == {"title": "Preço baixo", "body": "R$ 90,00", "product": 3}


def test_request_is_signed_with_the_pc_alert_key_for_that_push_service(session, phone):
    """A entrega é assinada com a chave VAPID do PC para aquele serviço de push."""
    me = devices.identity(session)
    sent = {}

    def handler(request):
        """Guarda a assinatura e aceita.

        Args:
            request: Requisição feita.

        Returns:
            Resposta 201.
        """
        sent["auth"] = request.headers["authorization"]
        return httpx.Response(201)

    push.send(phone["subscription"], {"title": "x"}, me.vapid_private, client=_client(handler))

    scheme, params = sent["auth"].split(" ", 1)
    fields = dict(p.strip().split("=", 1) for p in params.split(","))
    assert scheme == "vapid"
    assert fields["k"] == me.vapid_public
    public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), base64.urlsafe_b64decode(me.vapid_public + "==")
    )
    header, body, signature = fields["t"].split(".")
    raw = base64.urlsafe_b64decode(signature + "==")
    der = encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:]))
    public.verify(der, f"{header}.{body}".encode(), ec.ECDSA(hashes.SHA256()))  # erro se falso
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    assert claims["aud"] == "https://web.push.apple.com"
    assert claims["sub"].startswith("https://")


def test_subscription_gone_is_reported_so_the_device_loses_it(session, phone):
    """Assinatura cancelada (410) é informada para o aparelho perdê-la."""
    me = devices.identity(session)

    result = push.send(
        phone["subscription"],
        {"title": "x"},
        me.vapid_private,
        client=_client(lambda r: httpx.Response(410)),
    )

    assert result is push.Result.gone


def test_push_service_down_is_a_failure_that_does_not_raise(session, phone):
    """Serviço de push fora do ar é falha, sem levantar erro."""
    me = devices.identity(session)

    def boom(request):
        """Simula o serviço fora do ar.

        Args:
            request: Requisição feita.

        Raises:
            httpx.ConnectError: Sempre.
        """
        raise httpx.ConnectError("sem rede")

    assert push.send(phone["subscription"], {"t": 1}, me.vapid_private, client=_client(boom)) is (
        push.Result.failed
    )
    assert (
        push.send(
            phone["subscription"],
            {"t": 1},
            me.vapid_private,
            client=_client(lambda r: httpx.Response(500)),
        )
        is push.Result.failed
    )


def test_broken_subscription_is_a_failure(session):
    """Assinatura quebrada é falha, sem levantar erro."""
    me = devices.identity(session)

    assert push.send({"endpoint": "x"}, {"t": 1}, me.vapid_private) is push.Result.failed
