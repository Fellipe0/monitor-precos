"""Outro PC usando o PC principal, de ponta a ponta: o principal (Sync) e o outro PC (Link)
conversam por um relay Nostr de mentira em 127.0.0.1 e pela conexão direta (WebRTC)."""

import asyncio
import contextlib
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from mobile_relay import FakeRelay, Phone, wait_for
from sqlmodel import SQLModel

from app import db
from app.config import settings
from app.mobile import crypto, devices, link, sync, tunnel
from app.models import Product, ProductStatus
from helpers import make_offer, make_product


@pytest.fixture
def engine(tmp_path, monkeypatch):
    # Duas threads (a do Sync e a do teste) no mesmo banco: arquivo em WAL, como no app.
    file_engine = db.make_engine(f"sqlite:///{tmp_path / 'main.db'}")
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
def main_pc(engine, relay, monkeypatch):
    """O PC principal, servindo o app de verdade (sem rede: direto no ASGI)."""
    from app.main import app

    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.http_transport = httpx.ASGITransport(app=app)
    running.start()
    yield running
    running.stop()


@pytest.fixture
def other_pc(tmp_path):
    connection = link.Link(config_file=tmp_path / "outro-pc" / "pc_principal.json")
    yield connection
    connection.stop()


def _code() -> str:
    with db.new_session() as s:
        device, _ = devices.start_pairing(s)
        return devices.connection_code(s, device)


def _connect(main_pc, other_pc, name="Notebook da sala") -> None:
    code = _code()
    main_pc.refresh()
    wait_for(lambda: main_pc.subscribed_to_hellos() >= 1)
    other_pc.connect(code, name)
    wait_for(lambda: other_pc.status()["state"] == "connected")


def _get(other_pc, path: str, **kwargs) -> tunnel.Reply:
    return asyncio.run(other_pc.fetch("GET", path, **kwargs))


def test_other_pc_with_the_code_opens_the_main_pc_list(session, main_pc, other_pc):
    make_offer(session, make_product(session, title="Cooktop Dako"), "kabum", price="1899.90")

    _connect(main_pc, other_pc)
    page = _get(other_pc, "/")

    assert page.status == 200
    assert "Cooktop Dako" in page.body.decode()
    with db.new_session() as s:
        assert [c.name for c in devices.computers(s)] == ["Notebook da sala"]
        assert devices.phones(s) == []


def test_other_pc_changes_things_on_the_main_pc(session, main_pc, other_pc):
    product = make_product(session, title="Lava-louças")
    _connect(main_pc, other_pc)

    reply = asyncio.run(
        other_pc.fetch(
            "POST",
            f"/products/{product.id}/status",
            headers={"content-type": "application/x-www-form-urlencoded"},
            body=b"status=paused",
        )
    )

    assert reply.status in (200, 303)
    with db.new_session() as s:
        assert s.get(Product, product.id).status == ProductStatus.paused


def test_other_pc_keeps_its_connection_after_closing_and_opening(
    session, main_pc, other_pc, tmp_path
):
    make_product(session, title="Air fryer")
    _connect(main_pc, other_pc)
    other_pc.stop()

    reopened = link.Link(config_file=other_pc.config_file)
    try:
        assert reopened.active
        reopened.start()
        page = asyncio.run(reopened.fetch("GET", "/"))
        assert "Air fryer" in page.body.decode()
        assert reopened.status()["server_name"] == other_pc.status()["server_name"]
    finally:
        reopened.stop()


def test_big_page_arrives_whole(engine, relay, other_pc, monkeypatch):
    big = FastAPI()

    @big.get("/grande")
    def grande():
        return PlainTextResponse("preço " * 40_000)

    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.http_transport = httpx.ASGITransport(app=big)
    running.start()
    try:
        _connect(running, other_pc)
        page = _get(other_pc, "/grande")
    finally:
        running.stop()

    assert page.body.decode() == "preço " * 40_000


def test_main_pc_forwards_the_request_as_its_own_page(engine, relay, other_pc, monkeypatch):
    echo = FastAPI()

    @echo.post("/eco")
    async def eco(request: Request):
        return {
            "host": request.headers.get("host"),
            "origin": request.headers.get("origin"),
            "remote": request.headers.get(tunnel.REMOTE_HEADER),
            "hx": request.headers.get("hx-request"),
            "cookie": request.headers.get("cookie"),
            "body": (await request.body()).decode(),
        }

    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.http_transport = httpx.ASGITransport(app=echo)
    running.start()
    try:
        _connect(running, other_pc, name="Escritório")
        reply = asyncio.run(
            other_pc.fetch(
                "POST",
                "/eco",
                headers={
                    "host": "127.0.0.1:9123",
                    "origin": "https://site-malicioso.example",
                    "hx-request": "true",
                    "cookie": "x=1",
                    tunnel.REMOTE_HEADER: "forjado",
                },
                body=b"a=1",
            )
        )
    finally:
        running.stop()

    import json

    seen = json.loads(reply.body)
    assert seen["host"] == "127.0.0.1:9123"  # links montados pelo principal: janela de quem pediu
    assert seen["origin"] is None
    assert seen["cookie"] is None
    assert unquote(seen["remote"]) == "Escritório"  # quem pediu, posto pelo principal
    assert seen["hx"] == "true"
    assert seen["body"] == "a=1"


def test_main_pc_ignores_a_host_that_is_not_this_computer(engine, relay, other_pc, monkeypatch):
    echo = FastAPI()

    @echo.get("/host")
    async def host(request: Request):
        return {"host": request.headers.get("host")}

    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.http_transport = httpx.ASGITransport(app=echo)
    running.start()
    try:
        _connect(running, other_pc)
        reply = asyncio.run(other_pc.fetch("GET", "/host", headers={"host": "evil.example"}))
    finally:
        running.stop()

    assert reply.body == b'{"host":"127.0.0.1:8765"}'


def test_main_pc_update_and_debug_are_not_for_other_pcs(session, main_pc, other_pc):
    _connect(main_pc, other_pc)

    update = asyncio.run(other_pc.fetch("POST", "/update"))
    debug = asyncio.run(other_pc.fetch("POST", "/debug/test-notification"))

    assert update.status == 403
    assert debug.status == 403


def test_main_pc_does_not_show_its_own_update_notice_to_other_pcs(session, main_pc, other_pc):
    from app.services import updater

    updater.state.available = updater.Release("9.9.9", "https://exemplo/", None, None, None)
    _connect(main_pc, other_pc)

    page = _get(other_pc, "/").body.decode()

    assert "9.9.9" not in page


def test_removed_pc_loses_access_right_away(session, main_pc, other_pc):
    _connect(main_pc, other_pc)
    assert _get(other_pc, "/").status == 200

    with db.new_session() as s:
        devices.remove(s, devices.computers(s)[0].id)
    main_pc.refresh()

    with pytest.raises(link.Removed):
        _get(other_pc, "/")
    assert other_pc.status()["state"] == "removed"


def test_wrong_code_is_refused_before_anything_happens(other_pc):
    for code in ("", "abc", "PM1-xxxx", "https://exemplo.com/#p=@@@"):
        with pytest.raises(link.InvalidCode):
            other_pc.connect(code, "Notebook")
    assert not other_pc.active


def test_link_of_the_phone_qr_code_also_works_as_code(session, main_pc, other_pc):
    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    main_pc.refresh()
    wait_for(lambda: main_pc.subscribed_to_hellos() >= 1)

    other_pc.connect(url, "Notebook")

    wait_for(lambda: other_pc.status()["state"] == "connected")


def test_main_pc_off_gives_up_with_unavailable(engine, relay, other_pc, monkeypatch):
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    code = _code()  # código válido, mas o principal nunca liga
    other_pc.connect(code, "Notebook")

    with pytest.raises(link.Unavailable):
        asyncio.run(other_pc.fetch("GET", "/", connect_timeout=1.5))
    assert other_pc.status()["state"] == "offline"


def test_disconnect_forgets_the_main_pc(session, main_pc, other_pc):
    _connect(main_pc, other_pc)

    other_pc.disconnect()

    assert not other_pc.active
    assert not other_pc.config_file.exists()
    assert other_pc.status()["state"] == "off"


def test_phone_cannot_open_main_pc_pages(session, main_pc, relay):
    """O celular só lê a lista: pedir uma página pelo canal direto dá 403."""
    from test_mobile_sync import _direct

    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    main_pc.refresh()
    phone = Phone(relay, url)
    wait_for(lambda: main_pc.subscribed_to_hellos() >= 1)
    phone.hello("iPhone")
    wait_for(lambda: devices_named("iPhone"))

    reply = asyncio.run(_direct_http(phone, _direct))

    assert reply["s"] == 403


def devices_named(name):
    with db.new_session() as s:
        return [d for d in devices.phones(s) if d.name == name]


async def _direct_http(phone, _direct):
    """O pedido de página vai como o outro PC manda; a resposta volta em pedaços "chunk"."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    channel = pc.createDataChannel("pm")
    joiner = tunnel.Joiner()
    done = asyncio.get_running_loop().create_future()

    @channel.on("open")
    def _open():
        for frame in tunnel.frames("http", 1, tunnel.request_payload("GET", "/", {}, b"")):
            channel.send(frame)

    @channel.on("message")
    def _message(raw):
        got = joiner.add(raw)
        if got and not done.done():
            done.set_result(got[1])

    try:
        await pc.setLocalDescription(await pc.createOffer())
        await asyncio.to_thread(phone.signal, {"t": "offer", "sdp": pc.localDescription.sdp})
        answer = await asyncio.to_thread(wait_for, lambda: phone.answers())
        await pc.setRemoteDescription(RTCSessionDescription(answer[-1]["sdp"], "answer"))
        return await asyncio.wait_for(done, 30)
    finally:
        # Como em test_mobile_sync._direct: no Windows o aioice às vezes não fecha a tempo, e
        # fechar a conexão nunca pode derrubar o teste.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(pc.close(), 5)


def test_phones_get_the_mailbox_and_computers_do_not(session, main_pc, relay, other_pc):
    _connect(main_pc, other_pc)
    with db.new_session() as s:
        secret = devices.secret_of(devices.computers(s)[0])

    with pytest.raises(AssertionError):
        wait_for(lambda: relay.stored_with_tag(crypto.channel_tag(secret, "snapshot")), timeout=1.0)


# ------------------------------------------------------------------ pedaços do canal direto


def test_frames_join_back_in_any_order():
    payload = {"status": 200, "body": "x" * 50_000}
    frames = tunnel.frames("res", 7, payload)
    joiner = tunnel.Joiner()

    results = [joiner.add(f) for f in reversed(frames)]

    assert len(frames) > 2
    assert results[:-1] == [None] * (len(frames) - 1)
    assert results[-1] == (7, {"t": "res", **payload})


def test_joiner_ignores_garbage_and_other_messages():
    joiner = tunnel.Joiner()

    assert joiner.add("não é json") is None
    assert joiner.add('{"t": "pong"}') is None
    assert joiner.add('{"t": "chunk", "id": 1, "i": 5, "of": 2, "data": ""}') is None


def test_request_and_reply_keep_binary_bodies():
    raw = bytes(range(256))
    req = tunnel.request_payload("POST", "/x?a=1", {"Content-Type": "a/b"}, raw)
    reply = tunnel.Reply.from_payload(
        tunnel.response_payload(201, [("content-type", "image/png")], raw)
    )

    assert tunnel.request_body(req) == raw
    assert req["h"] == {"content-type": "a/b"}
    assert reply.status == 201
    assert reply.body == raw
    assert reply.headers == [("content-type", "image/png")]


def test_main_pc_turned_on_later_is_found_alone(session, engine, relay, other_pc, monkeypatch):
    from app.main import app

    monkeypatch.setattr(link, "ANSWER_SECONDS", 0.5)
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    make_product(session, title="Geladeira")
    other_pc.connect(_code(), "Notebook")  # principal ainda desligado
    wait_for(lambda: other_pc.status()["state"] == "offline")

    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    running.http_transport = httpx.ASGITransport(app=app)
    running.start()
    try:
        page = asyncio.run(other_pc.fetch("GET", "/", connect_timeout=40))
    finally:
        running.stop()

    assert "Geladeira" in page.body.decode()


def test_main_pc_restarted_the_other_pc_reconnects(session, main_pc, other_pc, monkeypatch):
    from app.main import app

    monkeypatch.setattr(link, "ANSWER_SECONDS", 0.5)
    make_product(session, title="Micro-ondas")
    _connect(main_pc, other_pc)
    main_pc.stop()  # app do principal fechado: a conexão direta cai
    wait_for(lambda: other_pc.status()["state"] != "connected")

    again = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    again.http_transport = httpx.ASGITransport(app=app)
    again.start()
    try:
        page = asyncio.run(other_pc.fetch("GET", "/", connect_timeout=40))
    finally:
        again.stop()

    assert "Micro-ondas" in page.body.decode()
