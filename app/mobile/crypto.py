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
    """Codifica em base64 para URL, sem o "=" do fim.

    Args:
        data: Bytes a codificar.

    Returns:
        O texto em base64url.
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    """Decodifica base64 para URL, com ou sem o "=" do fim.

    Args:
        text: Texto em base64url.

    Returns:
        Os bytes decodificados.
    """
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Keys:
    """Par de chaves Nostr (secp256k1). Sem argumento, cria um novo.

    Attributes:
        private: Chave privada.
        public: Chave pública x-only, em hex (o "pubkey" dos eventos).
    """

    def __init__(self, secret_hex: str | None = None):
        """Carrega a chave privada dada ou cria uma nova.

        Args:
            secret_hex: Chave privada em hex; None cria uma aleatória.
        """
        self.private = PrivateKey(bytes.fromhex(secret_hex)) if secret_hex else PrivateKey()
        self.public = PublicKeyXOnly.from_secret(self.private.secret).format().hex()

    @property
    def secret_hex(self) -> str:
        """Chave privada em hex, para guardar no banco."""
        return self.private.secret.hex()


def _event_id(pubkey: str, created_at: int, kind: int, tags: list, content: str) -> str:
    """Calcula o id de um evento Nostr (NIP-01).

    Args:
        pubkey: Chave pública do autor, em hex.
        created_at: Momento da criação (epoch, segundos).
        kind: Tipo do evento.
        tags: Etiquetas do evento.
        content: Conteúdo do evento.

    Returns:
        O SHA-256 da serialização canônica, em hex.
    """
    serial = json.dumps(
        [0, pubkey, created_at, kind, tags, content], separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serial.encode()).hexdigest()


def sign_event(keys: Keys, kind: int, tags: list, content: str) -> dict:
    """Cria e assina (Schnorr) um evento Nostr.

    Args:
        keys: Chaves do autor.
        kind: Tipo do evento.
        tags: Etiquetas do evento.
        content: Conteúdo do evento (normalmente já cifrado).

    Returns:
        O evento completo, com id e assinatura.
    """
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
    """Confere o id e a assinatura de um evento Nostr.

    Args:
        event: Evento recebido de um relay.

    Returns:
        True se o id confere e a assinatura é válida; False para evento mal formado.
    """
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
    """Comprime (zlib) e cifra (AES-256-GCM) o conteúdo para o celular.

    Args:
        secret: Chave do aparelho (32 bytes).
        payload: Dados serializáveis em JSON.
        nonce: Nonce fixo, só para os vetores de teste; no uso normal é aleatório.

    Returns:
        Nonce + texto cifrado, em base64url.
    """
    nonce = nonce or os.urandom(NONCE_BYTES)
    packed = zlib.compress(json.dumps(payload, separators=(",", ":")).encode(), 9)
    return b64url(nonce + AESGCM(secret).encrypt(nonce, packed, None))


def decrypt(secret: bytes, content: str):
    """Decifra e descomprime o conteúdo vindo do celular.

    Args:
        secret: Chave do aparelho (32 bytes).
        content: Texto gerado por encrypt().

    Returns:
        Os dados decodificados do JSON.

    Raises:
        DecryptError: Conteúdo de outra chave, corrompido ou que não é nosso.
    """
    try:
        raw = unb64url(content)
        packed = AESGCM(secret).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], None)
        return json.loads(zlib.decompress(packed))
    except (InvalidTag, ValueError, binascii.Error, zlib.error) as exc:
        raise DecryptError(str(exc)) from exc


def channel_tag(secret: bytes, purpose: str) -> str:
    """Etiqueta "d" dos eventos guardados nos relays.

    Acha a caixa certa sem expor a chave.

    Args:
        secret: Chave do aparelho.
        purpose: Para que serve a caixa (ex.: a lista de produtos).

    Returns:
        A etiqueta, "pm-" seguido de 32 caracteres hex.
    """
    digest = hashlib.sha256(b"price-monitor/" + purpose.encode() + b"/" + secret).hexdigest()
    return "pm-" + digest[:32]
