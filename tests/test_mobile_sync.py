"""Sincronização com o celular de ponta a ponta, por relays Nostr de mentira em 127.0.0.1."""

import asyncio
import contextlib
import json

import pytest
from mobile_relay import FakeRelay, Phone, wait_for
from sqlmodel import SQLModel

from app import db
from app.config import settings
from app.mobile import crypto, devices, sync
from app.services import adding
from helpers import make_offer, make_product


@pytest.fixture
def engine(tmp_path, monkeypatch):
    # A sincronização lê e grava o banco na própria thread enquanto o teste também usa. O banco
    # em memória dos outros testes é uma conexão só, e duas threads nela derrubam o Python no
    # Windows (access violation). Aqui é o mesmo banco do app: arquivo em WAL, uma conexão por
    # thread, leitura sem travar gravação.
    file_engine = db.make_engine(f"sqlite:///{tmp_path / 'sync.db'}")
    SQLModel.metadata.create_all(file_engine)
    monkeypatch.setattr(db, "engine", file_engine)
    yield file_engine
    file_engine.dispose()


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
    from aiortc import RTCConfiguration, RTCPeerConnection

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))  # sem STUN: tudo em 127.0.0.1
    try:
        return await asyncio.wait_for(_ask(pc, phone, request), 60)
    finally:
        # Fechar a conexão nunca segura o teste: se travar, o asyncio.run ficaria esperando.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(pc.close(), 5)


async def _ask(pc, phone: Phone, request: dict) -> dict:
    from aiortc import RTCSessionDescription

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
    return await done


def _product(n: int, history: int, offers: int) -> dict:
    return {
        "id": n,
        "title": f"Produto {n} " + "nome comprido " * 5,
        "offers": [
            {"store": f"L{i}", "price": f"{i}.00", "url": f"https://l{i}/{n}"}
            for i in range(offers)
        ],
        "history": [
            {"d": f"2026-11-{d:02d}", "avg": f"{n}{d}.00", "low": "1.00"} for d in range(history)
        ],
    }


def test_small_list_goes_whole_to_the_mailbox():
    data = {"generated_at": 1, "products": [_product(1, 30, 3)]}

    assert sync.mailbox_payload(data) == {"t": "snapshot", "data": data}


def test_list_too_big_for_relays_goes_without_history_then_with_fewer_offers(monkeypatch):
    data = {"generated_at": 1, "products": [_product(n, 30, 10) for n in range(40)]}

    no_history_data = {**data, "products": [{**p, "history": []} for p in data["products"]]}
    no_history_size = len(
        crypto.encrypt(b"\0" * 32, {"t": "snapshot", "data": no_history_data, "partial": True})
    )
    monkeypatch.setattr(sync, "MAILBOX_LIMIT", no_history_size - 1)
    slim = sync.mailbox_payload(data)
    assert slim["partial"] is True
    assert all(p["history"] == [] for p in slim["data"]["products"])
    assert all(len(p["offers"]) <= 3 for p in slim["data"]["products"])

    whole = len(crypto.encrypt(b"\0" * 32, {"t": "snapshot", "data": data}))
    monkeypatch.setattr(sync, "MAILBOX_LIMIT", whole - 1)
    no_history = sync.mailbox_payload(data)
    assert all(p["history"] == [] for p in no_history["data"]["products"])
    assert len(no_history["data"]["products"][0]["offers"]) == 10


def test_garbage_from_a_relay_is_ignored():
    received = []

    async def on_event(event):
        received.append(event)

    relays = sync.Relays([], on_event)
    good = crypto.sign_event(crypto.Keys(), 1, [], "x")

    async def feed():
        await relays._handle("r", "não é json")
        await relays._handle("r", json.dumps(["EVENT", "pm", {**good, "sig": "00" * 64}]))
        await relays._handle("r", json.dumps(["EVENT", "pm", good]))
        await relays._handle("r", json.dumps(["EVENT", "pm", good]))  # repetido de outro relay
        await relays._handle("r", json.dumps(["OK", "id", False, "bloqueado"]))

    asyncio.run(feed())

    assert received == [good]


def test_phone_adds_a_product_by_link_and_the_pc_starts_tracking_it(
    session, service, relay, monkeypatch
):
    searched = []
    monkeypatch.setattr(sync.discovery, "run_reserved", searched.append)

    def add_from_link(s, url, title=None):
        product = make_product(s, title="Cooktop do celular")
        make_offer(s, product, "kabum", price="1500.00")
        return adding.Added(ok=True, product_id=product.id, title=product.title)

    monkeypatch.setattr(sync.adding, "add_from_link", add_from_link)
    service.start()
    phone = _pair(service, relay)

    phone.signal({"t": "add", "req": "r1", "url": "https://www.kabum.com.br/produto/1"})

    reply = wait_for(lambda: [a for a in phone.answers() if a.get("t") == "added"])[0]
    assert reply == {"t": "added", "req": "r1", "ok": True, "id": reply["id"],
                     "title": "Cooktop do celular", "error": None, "needs_title": False,
                     "already": False}  # fmt: skip
    wait_for(lambda: searched == [reply["id"]])  # busca nas outras lojas já começou
    wait_for(
        lambda: any(
            p["title"] == "Cooktop do celular"
            for p in (phone.mailbox("snapshot") or {}).get("data", {}).get("products", [])
        )
    )


def test_refused_link_answers_the_reason(session, service, relay, monkeypatch):
    monkeypatch.setattr(
        sync.adding,
        "add_from_link",
        lambda s, url, title=None: adding.Added(ok=False, error="Link inválido: x"),
    )
    service.start()
    phone = _pair(service, relay)

    phone.signal({"t": "add", "req": "r2", "url": "nada"})

    reply = wait_for(lambda: [a for a in phone.answers() if a.get("t") == "added"])[0]
    assert reply["ok"] is False and reply["error"] == "Link inválido: x"


def test_add_from_a_phone_that_is_not_paired_is_ignored(session, service, relay, monkeypatch):
    called = []
    monkeypatch.setattr(sync.adding, "add_from_link", lambda *a, **k: called.append(a))
    service.start()
    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    stranger = Phone(relay, url)  # leu o QR code mas não mandou o "olá"

    stranger.signal({"t": "add", "req": "r3", "url": "https://www.kabum.com.br/produto/1"})

    with pytest.raises(AssertionError):
        wait_for(lambda: called, timeout=1.5)
