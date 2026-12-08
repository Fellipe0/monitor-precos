"""Confere se o app tem tudo o que o celular usa.

Inclusive o app instalado pelo PyInstaller: criptografia, QR code, notificação e conexão
direta. O teste do instalador (packaging/smoke_test.sh) chama GET /mobile/selftest e
falha se algum item faltar.
"""

import asyncio
import os

from app.mobile import crypto


def _crypto() -> None:
    """Assina, cifra e decifra um evento Nostr de teste.

    Raises:
        RuntimeError: A assinatura ou a criptografia não confere.
    """
    keys, secret = crypto.Keys(), os.urandom(32)
    event = crypto.sign_event(keys, 30078, [], crypto.encrypt(secret, {"ok": True}))
    if not crypto.verify_event(event) or crypto.decrypt(secret, event["content"]) != {"ok": True}:
        raise RuntimeError("assinatura ou criptografia não confere")


def _qrcode() -> None:
    """Gera um QR code de teste em SVG.

    Raises:
        RuntimeError: O QR code saiu vazio.
    """
    import segno

    if "<svg" not in segno.make("https://exemplo/#p=teste").svg_inline():
        raise RuntimeError("QR code vazio")


def _push() -> None:
    """Cifra uma notificação Web Push para um celular de mentira.

    Raises:
        RuntimeError: A notificação não foi cifrada.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from pywebpush import WebPusher

    phone = ec.generate_private_key(ec.SECP256R1()).public_key()
    point = phone.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    subscription = {
        "endpoint": "https://exemplo/push",
        "keys": {"p256dh": crypto.b64url(point), "auth": crypto.b64url(os.urandom(16))},
    }
    if not WebPusher(subscription).encode(b"teste")["body"]:
        raise RuntimeError("notificação não foi cifrada")


def _webrtc() -> None:
    """Cria uma oferta WebRTC com canal de dados.

    Raises:
        RuntimeError: A oferta saiu sem canal de dados.
    """
    from aiortc import RTCPeerConnection

    async def offer() -> str:
        """Cria uma conexão WebRTC e devolve a oferta dela.

        Returns:
            O SDP da oferta.
        """
        peer = RTCPeerConnection()
        peer.createDataChannel("pm")
        await peer.setLocalDescription(await peer.createOffer())
        sdp = peer.localDescription.sdp
        await peer.close()
        return sdp

    if "webrtc-datachannel" not in asyncio.run(offer()):
        raise RuntimeError("oferta WebRTC sem canal de dados")


CHECKS = {"crypto": _crypto, "qrcode": _qrcode, "push": _push, "webrtc": _webrtc}


def run() -> dict:
    """Roda todas as conferências sem derrubar o app quando uma falha.

    Returns:
        {"ok": tudo passou, "checks": {nome: "ok" ou "falhou: motivo"}}.
    """
    checks = {}
    for name, check in CHECKS.items():
        try:
            check()
            checks[name] = "ok"
        except Exception as exc:  # o relatório diz o que falhou, sem derrubar o app
            checks[name] = f"falhou: {exc}"
    return {"ok": all(v == "ok" for v in checks.values()), "checks": checks}
