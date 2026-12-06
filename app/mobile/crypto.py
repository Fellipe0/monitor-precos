"""Chaves, assinatura e criptografia da conversa PC ↔ celular.

Cada mensagem é um evento Nostr (NIP-01) assinado com Schnorr/secp256k1. O conteúdo vai
comprimido (zlib) e cifrado com AES-256-GCM pela chave do aparelho, criada no pareamento e
conhecida só pelo PC e por aquele celular. Os relays públicos veem chaves públicas aleatórias,
uma etiqueta derivada da chave e bytes cifrados.

O app do celular (mobile/src/crypto.js) faz exatamente o mesmo; tests/fixtures/mobile/
vectors.json é conferido pelos dois lados.
"""

import base64
import binascii
import hashlib
import json
import os
import time
import zlib

from coincurve import PrivateKey, PublicKeyXOnly
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


class DecryptError(ValueError):
    """Conteúdo de outra chave, corrompido ou que não é nosso."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Keys:
    """Par de chaves Nostr (secp256k1). Sem argumento, cria um novo."""

    def __init__(self, secret_hex: str | None = None):
        self.private = PrivateKey(bytes.fromhex(secret_hex)) if secret_hex else PrivateKey()
        self.public = PublicKeyXOnly.from_secret(self.private.secret).format().hex()

    @property
    def secret_hex(self) -> str:
        return self.private.secret.hex()


def _event_id(pubkey: str, created_at: int, kind: int, tags: list, content: str) -> str:
    serial = json.dumps(
        [0, pubkey, created_at, kind, tags, content], separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serial.encode()).hexdigest()


def sign_event(keys: Keys, kind: int, tags: list, content: str) -> dict:
    created_at = int(time.time())
    event_id = _event_id(keys.public, created_at, kind, tags, content)
    signature = keys.private.sign_schnorr(bytes.fromhex(event_id), os.urandom(32))
    return {
        "id": event_id,
        "pubkey": keys.public,
        "created_at": created_at,
        "kind": kind,
        "tags": tags,
        "content": content,
        "sig": signature.hex(),
    }


def verify_event(event: dict) -> bool:
    try:
        expected = _event_id(
            event["pubkey"], event["created_at"], event["kind"], event["tags"], event["content"]
        )
        if expected != event["id"]:
            return False
        key = PublicKeyXOnly(bytes.fromhex(event["pubkey"]))
        return key.verify(bytes.fromhex(event["sig"]), bytes.fromhex(event["id"]))
    except (KeyError, TypeError, ValueError):
        return False


def encrypt(secret: bytes, payload, nonce: bytes | None = None) -> str:
    """`nonce` só para os vetores de teste: no uso normal é sempre aleatório."""
    nonce = nonce or os.urandom(NONCE_BYTES)
    packed = zlib.compress(json.dumps(payload, separators=(",", ":")).encode(), 9)
    return b64url(nonce + AESGCM(secret).encrypt(nonce, packed, None))


def decrypt(secret: bytes, content: str):
    try:
        raw = unb64url(content)
        packed = AESGCM(secret).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], None)
        return json.loads(zlib.decompress(packed))
    except (InvalidTag, ValueError, binascii.Error, zlib.error) as exc:
        raise DecryptError(str(exc)) from exc


def channel_tag(secret: bytes, purpose: str) -> str:
    """Etiqueta "d" dos eventos guardados nos relays: acha a caixa certa sem expor a chave."""
    digest = hashlib.sha256(b"price-monitor/" + purpose.encode() + b"/" + secret).hexdigest()
    return "pm-" + digest[:32]
