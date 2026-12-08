"""Pareamento e lista de aparelhos: celulares e outros PCs.

O mesmo código serve para os dois. O celular lê o QR code; o outro PC recebe o mesmo conteúdo
como texto (`connection_code`) e diz no "olá" que é um PC (`"kind": "pc"`).

"Conectar celular" cria um aparelho esperando leitura, com chave própria, e o QR code com tudo o
que o app do celular precisa: a chave pública do PC, a chave do aparelho, os relays e a chave
das notificações. O celular lê o QR code e publica um "olá" cifrado com essa chave; o PC guarda a
chave pública do celular e, dali em diante, só conversa com ela.
"""

import json
import logging
import os
import socket
from dataclasses import dataclass
from datetime import timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlmodel import Session, col, delete, select

from app.config import settings
from app.mobile import crypto
from app.models import MobileDevice, MobileIdentity, utcnow

log = logging.getLogger(__name__)

KIND_SIGNAL = 21059  # efêmero: o relay só repassa (pedido e resposta da conexão direta)
KIND_STORED = 30078  # endereçável (NIP-78): o relay guarda o mais recente por autor + "d"
PAIRING_TTL = timedelta(minutes=15)
NAME_MAX = 40


@dataclass
class Identity:
    keys: crypto.Keys
    vapid_private: str  # PEM
    vapid_public: str  # base64url do ponto P-256 sem compressão (applicationServerKey)


def identity(session: Session) -> Identity:
    row = session.exec(select(MobileIdentity)).first()
    if row is None:
        vapid = ec.generate_private_key(ec.SECP256R1())
        pem = vapid.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        row = MobileIdentity(nostr_secret=crypto.Keys().secret_hex, vapid_private=pem)
        session.add(row)
        session.commit()
    key = serialization.load_pem_private_key(row.vapid_private.encode(), None)
    point = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return Identity(crypto.Keys(row.nostr_secret), row.vapid_private, crypto.b64url(point))


def pairing_url(session: Session, device: MobileDevice) -> str:
    me = identity(session)
    data = {
        "v": 1,
        "pc": me.keys.public,
        "k": device.secret,
        "r": list(settings.mobile_relays),
        "vapid": me.vapid_public,
    }
    blob = crypto.b64url(json.dumps(data, separators=(",", ":")).encode())
    return f"{settings.mobile_app_url}#p={blob}"


CODE_PREFIX = "PM1-"


def connection_code(session: Session, device: MobileDevice) -> str:
    """O conteúdo do QR code como texto, para colar no outro PC (com o nome deste PC)."""
    me = identity(session)
    data = {
        "v": 1,
        "pc": me.keys.public,
        "k": device.secret,
        "r": list(settings.mobile_relays),
        "n": socket.gethostname()[:NAME_MAX],
    }
    return CODE_PREFIX + crypto.b64url(json.dumps(data, separators=(",", ":")).encode())


def start_pairing(session: Session) -> tuple[MobileDevice, str]:
    device = MobileDevice(secret=crypto.b64url(os.urandom(32)), expires_at=utcnow() + PAIRING_TTL)
    session.add(device)
    session.commit()
    session.refresh(device)
    return device, pairing_url(session, device)


def secret_of(device: MobileDevice) -> bytes:
    return crypto.unb64url(device.secret)


def _open(device: MobileDevice, event: dict) -> dict | None:
    try:
        return crypto.decrypt(secret_of(device), event["content"])
    except crypto.DecryptError:
        return None


def _is_expired(device: MobileDevice) -> bool:
    deadline = device.expires_at
    if deadline is None:
        return False
    if deadline.tzinfo is None:  # SQLite devolve sem fuso; gravamos sempre em UTC
        deadline = deadline.replace(tzinfo=utcnow().tzinfo)
    return deadline < utcnow()


def accept_hello(session: Session, event: dict) -> MobileDevice | None:
    """ "Olá" do celular (evento endereçável com a etiqueta "hello" da chave do aparelho).

    Primeiro olá: pareia, se o QR code não venceu. Depois: só o mesmo celular atualiza o nome
    e a assinatura das notificações; outra chave pública com a mesma chave secreta é recusada.
    """
    if not crypto.verify_event(event):
        return None
    tag = next((t[1] for t in event.get("tags", []) if len(t) > 1 and t[0] == "d"), None)
    for device in session.exec(select(MobileDevice)).all():
        if tag != crypto.channel_tag(secret_of(device), "hello"):
            continue
        message = _open(device, event)
        if not message or message.get("t") != "hello":
            return None
        if device.pubkey is None:
            if _is_expired(device):
                log.info("Celular leu um QR code vencido; peça um novo no PC")
                return None
            device.pubkey = event["pubkey"]
            device.paired_at = utcnow()
            device.expires_at = None
            device.kind = "pc" if message.get("kind") == "pc" else "phone"
            log.info("Aparelho pareado (%s): %s", device.kind, message.get("name"))
        elif device.pubkey != event["pubkey"]:
            log.warning("Outro aparelho tentou usar a chave do aparelho %s; ignorado", device.id)
            return None
        device.name = str(message.get("name") or device.name)[:NAME_MAX]
        push = message.get("push")
        device.push_subscription = json.dumps(push) if push else None
        device.last_seen_at = utcnow()
        session.add(device)
        session.commit()
        session.refresh(device)
        return device
    return None


def paired(session: Session) -> list[MobileDevice]:
    return list(
        session.exec(
            select(MobileDevice)
            .where(col(MobileDevice.pubkey).is_not(None))
            .order_by(col(MobileDevice.paired_at))
        ).all()
    )


def phones(session: Session) -> list[MobileDevice]:
    return [d for d in paired(session) if d.kind != "pc"]


def computers(session: Session) -> list[MobileDevice]:
    return [d for d in paired(session) if d.kind == "pc"]


def waiting(session: Session) -> list[MobileDevice]:
    return [
        d
        for d in session.exec(select(MobileDevice).where(col(MobileDevice.pubkey).is_(None)))
        if not _is_expired(d)
    ]


def by_pubkey(session: Session, pubkey: str) -> MobileDevice | None:
    return session.exec(select(MobileDevice).where(MobileDevice.pubkey == pubkey)).first()


def seen(session: Session, pubkey: str) -> None:
    device = by_pubkey(session, pubkey)
    if device is not None:
        device.last_seen_at = utcnow()
        session.add(device)
        session.commit()


def remove(session: Session, device_id: int) -> MobileDevice | None:
    device = session.get(MobileDevice, device_id)
    if device is not None:
        session.delete(device)
        session.commit()
    return device


def drop_push(session: Session, device_id: int) -> None:
    """A assinatura venceu (o celular desinstalou o app ou tirou a permissão)."""
    device = session.get(MobileDevice, device_id)
    if device is not None:
        device.push_subscription = None
        session.add(device)
        session.commit()


def purge_expired(session: Session) -> None:
    session.exec(
        delete(MobileDevice).where(
            col(MobileDevice.pubkey).is_(None), col(MobileDevice.expires_at) < utcnow()
        )
    )
    session.commit()
