"""Sincronização com o celular de ponta a ponta, por relays Nostr de mentira em 127.0.0.1."""

import asyncio
import json

import pytest
from mobile_relay import FakeRelay, Phone, wait_for

from app import db
from app.config import settings
from app.mobile import devices, sync
from helpers import make_offer, make_product


@pytest.fixture
def relay():
    fake = FakeRelay()
    yield fake
    fake.close()


@pytest.fixture
def service(engine, relay, monkeypatch):
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    yield running
    running.stop()


def _pair(service, relay, name="iPhone", push=None) -> Phone:
    with db.new_session() as session:
        _, url = devices.start_pairing(session)
    service.refresh()
    phone = Phone(relay, url)
    wait_for(lambda: service.subscribed_to_hellos() >= 1)
    phone.hello(name, push)
    wait_for(lambda: _paired_names() == [name] or name in _paired_names())
    return phone


def _paired_names():
    with db.new_session() as session:
        return [d.name for d in devices.paired(session)]


def test_phone_reading_the_qr_code_gets_paired_and_receives_the_list(session, service, relay):
    make_offer(session, make_product(session, title="Cooktop"), "kabum", price="1899.90")
    service.start()

    phone = _pair(service, relay, name="Android")

    data = wait_for(lambda: phone.mailbox("snapshot"))
    assert data["t"] == "snapshot"
    assert data["data"]["products"][0]["title"] == "Cooktop"
    assert data["data"]["products"][0]["best"]["price"] == "1899.90"


def test_pc_keeps_sending_a_sign_of_life_while_open(session, service, relay):
    service.start()
    phone = _pair(service, relay)

    first = wait_for(lambda: phone.mailbox("beat"))
    later = wait_for(lambda: (b := phone.mailbox("beat")) and b["at"] > first["at"] and b)

    assert later["t"] == "beat"


def test_new_price_reaches_the_phone_without_any_action(session, service, relay):
    product = make_product(session, title="Lava-louças")
    service.start()
    phone = _pair(service, relay)
    wait_for(lambda: phone.mailbox("snapshot"))

    make_offer(session, product, "amazon", price="2999.00")

    wait_for(
        lambda: (
            (phone.mailbox("snapshot")["data"]["products"][0]["best"] or {}).get("price")
            == "2999.00"
        )
    )


def test_removed_phone_stops_receiving_updates(session, service, relay):
    service.start()
    phone = _pair(service, relay)
    wait_for(lambda: phone.mailbox("beat"))
    with db.new_session() as s:
        devices.remove(s, devices.paired(s)[0].id)
    service.refresh()
    last = phone.mailbox("beat")["at"]

    with pytest.raises(AssertionError):
        wait_for(lambda: phone.mailbox("beat")["at"] > last + 0.5, timeout=1.5)


def test_direct_connection_delivers_the_list(session, service, relay):
    make_offer(session, make_product(session, title="Notebook"), "kabum", price="4999.00")
    service.start()
    phone = _pair(service, relay)

    received = asyncio.run(_direct(phone, {"t": "get"}))

    assert received["t"] == "snapshot"
    assert received["data"]["products"][0]["title"] == "Notebook"


def test_big_list_arrives_whole_over_the_direct_connection(session, service, relay):
    for n in range(40):
        make_offer(session, make_product(session, title=f"Produto {n} " + "x" * 200), "kabum")
    service.start()
    phone = _pair(service, relay)

    received = asyncio.run(_direct(phone, {"t": "get"}))

    assert len(received["data"]["products"]) == 40


def test_connection_request_from_unpaired_phone_gets_no_answer(session, service, relay):
    service.start()
    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    stranger = Phone(relay, url)  # tem o QR code, mas nunca mandou o olá

    stranger.signal({"t": "offer", "sdp": "v=0"})

    with pytest.raises(AssertionError):
        wait_for(lambda: stranger.answers(), timeout=1.0)


def test_one_relay_down_does_not_stop_the_others(session, relay, engine, monkeypatch):
    monkeypatch.setattr(settings, "mobile_relays", ["ws://127.0.0.1:9", relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.start()
    try:
        phone = _pair(running, relay)
        assert wait_for(lambda: phone.mailbox("snapshot"))
    finally:
        running.stop()


def test_stop_is_quick_and_safe_twice(service):
    service.start()
    service.stop()
    service.stop()

    assert not service.running


def test_status_tells_how_many_relays_are_connected(session, service, relay):
    service.start()

    wait_for(lambda: service.status()["relays_connected"] == 1)
    assert service.status()["relays_total"] == 1


async def _direct(phone: Phone, request: dict) -> dict:
    """O celular abre a conexão direta, pede a lista e junta os pedaços."""
    from aiortc import RTCPeerConnection, RTCSessionDescription

    pc = RTCPeerConnection()
    channel = pc.createDataChannel("pm")
    parts: dict[int, str] = {}
    done = asyncio.get_running_loop().create_future()

    @channel.on("open")
    def _open():
        channel.send(json.dumps(request))

    @channel.on("message")
    def _message(raw):
        msg = json.loads(raw)
        if msg["t"] == "part":
            parts[msg["i"]] = msg["data"]
            if len(parts) == msg["of"] and not done.done():
                done.set_result(json.loads("".join(parts[i] for i in range(msg["of"]))))

    await pc.setLocalDescription(await pc.createOffer())
    await asyncio.to_thread(phone.signal, {"t": "offer", "sdp": pc.localDescription.sdp})
    answer = await asyncio.to_thread(wait_for, lambda: phone.answers())
    await pc.setRemoteDescription(RTCSessionDescription(answer[-1]["sdp"], "answer"))
    try:
        return await asyncio.wait_for(done, 30)
    finally:
        await pc.close()
