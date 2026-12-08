"""Notificação no celular (Web Push), enviada direto do PC.

O PC cifra a mensagem para o celular (RFC 8291, aes128gcm) e entrega ao serviço de push do
próprio navegador dele (Apple, Google, Mozilla), assinando com a chave VAPID do PC (RFC 8292).
Sem conta e sem servidor nosso; o serviço de push não consegue ler o conteúdo.
"""

import json
import logging
import time
from enum import Enum
from urllib.parse import urlsplit

import httpx
from py_vapid import Vapid02
from pywebpush import WebPusher

from app.config import settings

log = logging.getLogger(__name__)

TTL_SECONDS = 24 * 3600  # celular desligado: o serviço guarda por até 1 dia


class Result(Enum):
    """Resultado de uma entrega de notificação.

    Attributes:
        sent: O serviço de push aceitou a mensagem.
        gone: O celular cancelou a assinatura: não adianta tentar de novo.
        failed: Falhou agora (rede, recusa do serviço ou assinatura inválida).
    """

    sent = "sent"
    gone = "gone"  # o celular cancelou a assinatura: não adianta tentar de novo
    failed = "failed"


def _subject() -> str:
    """Contato que o serviço de push exige: o endereço do app do celular.

    Returns:
        A origem (https + domínio) do app do celular.
    """
    parts = urlsplit(settings.mobile_app_url)
    return f"https://{parts.netloc}"


def _headers(endpoint: str, vapid_pem: str) -> dict[str, str]:
    """Monta os cabeçalhos do Web Push, com a assinatura VAPID do PC.

    Args:
        endpoint: Endereço do serviço de push do celular.
        vapid_pem: Chave privada VAPID do PC, em PEM.

    Returns:
        Os cabeçalhos HTTP da entrega.
    """
    parts = urlsplit(endpoint)
    claims = {
        "sub": _subject(),
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int(time.time()) + 12 * 3600,
    }
    signed = Vapid02.from_pem(vapid_pem.encode()).sign(claims)
    return {
        "Authorization": signed["Authorization"],
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(TTL_SECONDS),
        "Urgency": "high",
    }


def send(
    subscription: dict, payload: dict, vapid_pem: str, client: httpx.Client | None = None
) -> Result:
    """Cifra a mensagem para o celular e entrega ao serviço de push dele.

    Falhas não levantam exceção: o alerta do PC segue de qualquer jeito.

    Args:
        subscription: Inscrição de push do celular (endpoint e chaves).
        payload: Conteúdo da notificação, enviado como JSON.
        vapid_pem: Chave privada VAPID do PC, em PEM.
        client: Cliente HTTP; sem ele, um é criado e fechado aqui.

    Returns:
        Result.sent, Result.gone (404/410: assinatura cancelada) ou Result.failed.
    """
    try:
        body = WebPusher(subscription).encode(json.dumps(payload).encode())["body"]
        headers = _headers(subscription["endpoint"], vapid_pem)
    except Exception as exc:  # assinatura quebrada: não derruba o alerta do PC
        log.warning("Assinatura de notificação inválida: %s", exc)
        return Result.failed
    own = client is None
    client = client or httpx.Client(timeout=15)
    try:
        response = client.post(subscription["endpoint"], content=body, headers=headers)
    except httpx.HTTPError as exc:
        log.warning("Serviço de notificação fora do ar: %s", exc)
        return Result.failed
    finally:
        if own:
            client.close()
    if response.status_code in (404, 410):
        return Result.gone
    if response.status_code >= 300:
        log.warning("Serviço de notificação recusou (%s): %s", response.status_code, response.text)
        return Result.failed
    return Result.sent
