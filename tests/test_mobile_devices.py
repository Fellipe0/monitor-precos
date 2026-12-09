"""Testes do pareamento e da lista de celulares."""

import json
from datetime import timedelta

from sqlmodel import select

from app.config import settings
from app.mobile import crypto, devices
from app.models import MobileDevice, utcnow


def _pairing_data(url: str) -> dict:
    """Dados do pareamento que vão no QR code.

    Args:
        url: Link do QR code.

    Returns:
        Os dados decodificados do fragmento #p=.
    """
    return json.loads(crypto.unb64url(url.split("#p=")[1]))


def _hello(device: MobileDevice, phone: crypto.Keys | None = None, **payload) -> dict:
    """Evento que o app do celular publica depois de ler o QR code.

    Args:
        device: Aparelho do pareamento.
        phone: Chaves do celular; padrão: novas.
        **payload: Campos que mudam o conteúdo do "olá".

    Returns:
        O evento assinado.
    """
    phone = phone or crypto.Keys()
    secret = crypto.unb64url(device.secret)
    content = crypto.encrypt(secret, {"t": "hello", "name": "iPhone", "push": None, **payload})
    tags = [["d", crypto.channel_tag(secret, "hello")]]
    return crypto.sign_event(phone, devices.KIND_STORED, tags, content)


def test_pc_identity_is_created_once_and_kept(session):
    """A identidade do PC é criada uma vez e mantida."""
    first = devices.identity(session)
    again = devices.identity(session)

    assert first.keys.public == again.keys.public
    assert first.vapid_public == again.vapid_public
    assert len(crypto.unb64url(first.vapid_public)) == 65  # ponto P-256 sem compressão


def test_pairing_qr_carries_pc_key_device_secret_relays_and_alert_key(session, monkeypatch):
    """O QR code traz a chave do PC, a do aparelho, os relays e a chave dos alertas."""
    monkeypatch.setattr(settings, "mobile_app_url", "https://exemplo.github.io/app/")
    monkeypatch.setattr(settings, "mobile_relays", ["wss://r1.example", "wss://r2.example"])

    device, url = devices.start_pairing(session)

    assert url.startswith("https://exemplo.github.io/app/#p=")
    data = _pairing_data(url)
    identity = devices.identity(session)
    assert data["pc"] == identity.keys.public
    assert data["k"] == device.secret
    assert data["r"] == ["wss://r1.example", "wss://r2.example"]
    assert data["vapid"] == identity.vapid_public
    assert device.paired_at is None


def test_each_pairing_gets_its_own_secret(session):
    """Cada pareamento tem a própria chave."""
    first, _ = devices.start_pairing(session)
    second, _ = devices.start_pairing(session)

    assert first.secret != second.secret


def test_hello_from_the_qr_code_pairs_the_phone(session):
    """O "olá" de quem leu o QR code pareia o celular."""
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    push = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "x", "auth": "y"}}

    paired = devices.accept_hello(session, _hello(device, phone, name="Android", push=push))

    assert paired.id == device.id
    assert paired.pubkey == phone.public
    assert paired.name == "Android"
    assert json.loads(paired.push_subscription) == push
    assert paired.paired_at is not None


def test_hello_after_the_qr_code_expired_is_ignored(session):
    """O "olá" depois do QR code vencido é ignorado."""
    device, _ = devices.start_pairing(session)
    device.expires_at = utcnow() - timedelta(seconds=1)
    session.add(device)
    session.commit()

    assert devices.accept_hello(session, _hello(device)) is None
    assert session.get(MobileDevice, device.id).pubkey is None


def test_hello_from_another_phone_with_a_leaked_secret_does_not_take_the_device(session):
    """Outro celular com a chave vazada não toma o aparelho."""
    device, _ = devices.start_pairing(session)
    owner = crypto.Keys()
    devices.accept_hello(session, _hello(device, owner))

    assert devices.accept_hello(session, _hello(device, crypto.Keys())) is None
    assert session.get(MobileDevice, device.id).pubkey == owner.public


def test_paired_phone_can_update_its_alert_subscription(session):
    """O celular pareado pode atualizar a assinatura dos alertas."""
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    devices.accept_hello(session, _hello(device, phone))
    push = {"endpoint": "https://push.example/novo", "keys": {"p256dh": "a", "auth": "b"}}

    devices.accept_hello(session, _hello(device, phone, push=push))

    assert json.loads(session.get(MobileDevice, device.id).push_subscription) == push


def test_hello_with_bad_signature_or_wrong_key_is_ignored(session):
    """O "olá" com assinatura ruim ou de outra chave é ignorado."""
    device, _ = devices.start_pairing(session)
    stranger = MobileDevice(secret=crypto.b64url(b"z" * 32))

    assert devices.accept_hello(session, {**_hello(device), "sig": "00" * 64}) is None
    assert devices.accept_hello(session, _hello(stranger)) is None


def test_removed_phone_is_forgotten(session):
    """Celular removido é esquecido."""
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    devices.accept_hello(session, _hello(device, phone))

    devices.remove(session, device.id)

    assert devices.paired(session) == []
    assert devices.by_pubkey(session, phone.public) is None


def test_paired_lists_only_finished_pairings(session):
    """A lista de pareados tem só os pareamentos concluídos."""
    pending, _ = devices.start_pairing(session)
    done, _ = devices.start_pairing(session)
    devices.accept_hello(session, _hello(done))

    assert [d.id for d in devices.paired(session)] == [done.id]
    assert pending.id in [d.id for d in devices.waiting(session)]


def test_expired_unused_pairings_are_cleaned_up(session):
    """Pareamentos vencidos sem leitura são apagados."""
    old, _ = devices.start_pairing(session)
    old.expires_at = utcnow() - timedelta(hours=1)
    session.add(old)
    session.commit()
    fresh, _ = devices.start_pairing(session)

    devices.purge_expired(session)

    ids = [d.id for d in session.exec(select(MobileDevice)).all()]
    assert ids == [fresh.id]


def test_seen_updates_last_contact(session):
    """Mensagem do celular atualiza o último contato."""
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    devices.accept_hello(session, _hello(device, phone))

    devices.seen(session, phone.public)

    assert session.get(MobileDevice, device.id).last_seen_at is not None


def _paired(session, name: str = "iPhone") -> tuple[MobileDevice, crypto.Keys]:
    """Celular já pareado.

    Args:
        session: Sessão do banco.
        name: Nome que o celular manda no "olá".

    Returns:
        O aparelho pareado e as chaves do celular, para ele mandar outro "olá".
    """
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    return devices.accept_hello(session, _hello(device, phone, name=name)), phone


def test_nickname_names_the_device_on_screen(session):
    """O apelido passa a ser o nome do aparelho na tela; sem apelido, vale o nome que ele mandou."""
    device, phone = _paired(session)
    assert devices.label(device) == "iPhone"

    renamed = devices.rename(session, device.id, "  iPhone da Ana  ")

    assert renamed.nickname == "iPhone da Ana"
    assert devices.label(renamed) == "iPhone da Ana"
    assert renamed.name == "iPhone"  # o nome que o aparelho mandou continua guardado


def test_empty_nickname_goes_back_to_the_device_name(session):
    """Apagar o apelido volta ao nome que o aparelho mandou."""
    device, phone = _paired(session)
    devices.rename(session, device.id, "Trabalho")

    renamed = devices.rename(session, device.id, "   ")

    assert renamed.nickname is None
    assert devices.label(renamed) == "iPhone"


def test_nickname_is_cut_to_the_name_limit(session):
    """Apelido longo é cortado no mesmo limite do nome."""
    device, phone = _paired(session)

    renamed = devices.rename(session, device.id, "x" * 100)

    assert len(renamed.nickname) == devices.NAME_MAX


def test_renaming_an_unknown_device_returns_none(session):
    """Renomear um aparelho que não existe não faz nada."""
    assert devices.rename(session, 999, "Casa") is None


def test_nickname_survives_when_the_phone_says_hello_again(session):
    """O apelido não some quando o celular manda outro "olá" (por exemplo, ao ligar os alertas)."""
    device, phone = _paired(session)
    devices.rename(session, device.id, "Celular da cozinha")

    again = devices.accept_hello(session, _hello(device, phone, name="iPhone 15"))

    assert again.name == "iPhone 15"
    assert again.nickname == "Celular da cozinha"
    assert devices.label(again) == "Celular da cozinha"
