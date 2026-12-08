"""Testes de chaves, assinatura e criptografia da conversa PC ↔ celular."""

import json
from pathlib import Path

import pytest

from app.mobile import crypto

VECTORS = Path(__file__).parent / "fixtures" / "mobile" / "vectors.json"


def test_signed_event_passes_verification_and_tampering_fails():
    """Evento assinado passa na verificação; alterado, não passa."""
    keys = crypto.Keys()
    event = crypto.sign_event(keys, 30078, [["d", "x"]], "conteúdo")

    assert crypto.verify_event(event)
    assert not crypto.verify_event({**event, "content": "outro"})
    assert not crypto.verify_event({**event, "id": "0" * 64})


def test_event_with_garbage_signature_is_rejected_without_error():
    """Evento com assinatura ou chave quebrada é recusado sem levantar erro."""
    event = crypto.sign_event(crypto.Keys(), 1, [], "x")

    assert not crypto.verify_event({**event, "sig": "zz"})
    assert not crypto.verify_event({**event, "pubkey": "00" * 32})
    assert not crypto.verify_event({"id": "1"})


def test_keys_survive_a_round_trip_through_their_secret():
    """Chaves recriadas a partir da chave privada têm a mesma chave pública."""
    keys = crypto.Keys()

    assert crypto.Keys(keys.secret_hex).public == keys.public


def test_encrypted_payload_only_opens_with_the_same_secret():
    """Conteúdo cifrado só abre com a mesma chave."""
    secret, other = b"k" * 32, b"o" * 32
    content = crypto.encrypt(secret, {"preço": "10,00"})

    assert crypto.decrypt(secret, content) == {"preço": "10,00"}
    with pytest.raises(crypto.DecryptError):
        crypto.decrypt(other, content)
    with pytest.raises(crypto.DecryptError):
        crypto.decrypt(secret, "não é base64!")


def test_large_payload_is_compressed_before_encryption():
    """Conteúdo grande é comprimido antes de ser cifrado."""
    payload = {"itens": ["mesmo texto repetido"] * 2000}

    assert len(crypto.encrypt(b"k" * 32, payload)) < len(json.dumps(payload)) / 10


def test_channel_tag_depends_on_the_secret_and_reveals_nothing_of_it():
    """A etiqueta da caixa depende da chave e não revela a chave."""
    secret = bytes(range(32))

    tag = crypto.channel_tag(secret, "snapshot")

    assert tag == crypto.channel_tag(secret, "snapshot")
    assert tag != crypto.channel_tag(secret, "hello")
    assert tag != crypto.channel_tag(b"x" * 32, "snapshot")
    assert secret.hex() not in tag


def test_shared_vectors_match_what_the_phone_app_checks():
    """O mesmo arquivo é conferido pelo app do celular (mobile/test): os dois lados batem."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    secret = crypto.unb64url(vectors["secret"])

    assert crypto.verify_event(vectors["event"])
    assert crypto.decrypt(secret, vectors["event"]["content"]) == vectors["payload"]
    assert crypto.Keys(vectors["private_key"]).public == vectors["event"]["pubkey"]
    for purpose, tag in vectors["tags"].items():
        assert crypto.channel_tag(secret, purpose) == tag
    assert (
        crypto.encrypt(secret, vectors["payload"], nonce=crypto.unb64url(vectors["nonce"]))
        == (vectors["event"]["content"])
    )
