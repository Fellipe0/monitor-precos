"""Sincronização com o celular de ponta a ponta, por relays Nostr de mentira em 127.0.0.1."""

import asyncio
import contextlib
import json
from decimal import Decimal

import pytest
from mobile_relay import FakeRelay, Phone, wait_for
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel

from app import db
from app.config import settings
from app.mobile import crypto, devices, sync
from app.models import Product, ProductStatus
from app.services import adding
from helpers import make_offer, make_product


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Banco em arquivo (WAL), como o do app, no lugar do banco em memória.

    A sincronização lê e grava o banco na própria thread enquanto o teste também usa; o
    banco em memória é uma conexão só, e duas threads nela derrubam o Python no Windows.

    Args:
        tmp_path: Pasta temporária do teste.
        monkeypatch: Fixture do pytest para trocar o engine.

    Yields:
        O engine do teste.
    """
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
    """Relay Nostr local, fechado no fim do teste.

    Yields:
        O relay.
    """
    fake = FakeRelay()
    yield fake
    fake.close()


@pytest.fixture
def service(engine, relay, monkeypatch):
    """Sincronização apontando para o relay local, com tempos curtos.

    Args:
        engine: Engine do teste.
        relay: Relay local.
        monkeypatch: Fixture do pytest para trocar as configurações.

    Yields:
        A sincronização, ainda desligada; parada no fim do teste.
    """
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    running = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    yield running
    running.stop()


def _pair(service, relay, name="iPhone", push=None) -> Phone:
    """Pareia um celular falso pelo relay, como o app do celular faria.

    Args:
        service: Sincronização ligada.
        relay: Relay local.
        name: Nome do celular.
        push: Assinatura de notificação, se houver.

    Returns:
        O celular pareado.
    """
    with db.new_session() as session:
        _, url = devices.start_pairing(session)
    service.refresh()
    phone = Phone(relay, url)
    wait_for(lambda: service.subscribed_to_hellos() >= 1)
    phone.hello(name, push)
    wait_for(lambda: _paired_names() == [name] or name in _paired_names())
    return phone


def _paired_names():
    """Nomes dos celulares pareados.

    Returns:
        Os nomes, do mais antigo para o mais novo.
    """
    with db.new_session() as session:
        return [d.name for d in devices.paired(session)]


def test_phone_reading_the_qr_code_gets_paired_and_receives_the_list(session, service, relay):
    """O celular que lê o QR code é pareado e recebe a lista."""
    make_offer(session, make_product(session, title="Cooktop"), "kabum", price="1899.90")
    service.start()

    phone = _pair(service, relay, name="Android")

    data = wait_for(lambda: phone.mailbox("snapshot"))
    assert data["t"] == "snapshot"
    assert data["data"]["products"][0]["title"] == "Cooktop"
    assert data["data"]["products"][0]["best"]["price"] == "1899.90"


def test_pc_keeps_sending_a_sign_of_life_while_open(session, service, relay):
    """Com o app aberto, o PC manda sinal de vida."""
    service.start()
    phone = _pair(service, relay)

    first = wait_for(lambda: phone.mailbox("beat"))
    later = wait_for(lambda: (b := phone.mailbox("beat")) and b["at"] > first["at"] and b)

    assert later["t"] == "beat"


def test_new_price_reaches_the_phone_without_any_action(session, service, relay):
    """Preço novo chega ao celular sem ninguém fazer nada."""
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
    """Celular removido para de receber atualizações."""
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
    """A conexão direta entrega a lista."""
    make_offer(session, make_product(session, title="Notebook"), "kabum", price="4999.00")
    service.start()
    phone = _pair(service, relay)

    received = asyncio.run(_direct(phone, {"t": "get"}))

    assert received["t"] == "snapshot"
    assert received["data"]["products"][0]["title"] == "Notebook"


def test_big_list_arrives_whole_over_the_direct_connection(session, service, relay):
    """Lista grande chega inteira pela conexão direta, em pedaços."""
    for n in range(40):
        make_offer(session, make_product(session, title=f"Produto {n} " + "x" * 200), "kabum")
    service.start()
    phone = _pair(service, relay)

    received = asyncio.run(_direct(phone, {"t": "get"}))

    assert len(received["data"]["products"]) == 40


def test_connection_request_from_unpaired_phone_gets_no_answer(session, service, relay):
    """Pedido de conexão de celular não pareado fica sem resposta."""
    service.start()
    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    stranger = Phone(relay, url)  # tem o QR code, mas nunca mandou o olá

    stranger.signal({"t": "offer", "sdp": "v=0"})

    with pytest.raises(AssertionError):
        wait_for(lambda: stranger.answers(), timeout=1.0)


def test_one_relay_down_does_not_stop_the_others(session, relay, engine, monkeypatch):
    """Um relay fora do ar não para os outros."""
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
    """Parar é rápido e pode ser chamado duas vezes."""
    service.start()
    service.stop()
    service.stop()

    assert not service.running


def test_status_tells_how_many_relays_are_connected(session, service, relay):
    """O estado diz quantos relays estão conectados."""
    service.start()

    wait_for(lambda: service.status()["relays_connected"] == 1)
    assert service.status()["relays_total"] == 1


async def _direct(phone: Phone, request: dict) -> dict:
    """O celular abre a conexão direta, pede a lista e junta os pedaços.

    Args:
        phone: Celular pareado.
        request: Pedido enviado pelo canal de dados.

    Returns:
        A mensagem recebida, já juntada.
    """
    from aiortc import RTCConfiguration, RTCPeerConnection

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))  # sem STUN: tudo em 127.0.0.1
    try:
        return await asyncio.wait_for(_ask(pc, phone, request), 60)
    finally:
        # Fechar a conexão nunca segura o teste: se travar, o asyncio.run ficaria esperando.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(pc.close(), 5)


async def _ask(pc, phone: Phone, request: dict) -> dict:
    """Negocia a conexão WebRTC pelo relay e espera a resposta completa.

    Args:
        pc: Conexão WebRTC do celular.
        phone: Celular pareado.
        request: Pedido enviado ao abrir o canal.

    Returns:
        A mensagem recebida, já juntada.
    """
    from aiortc import RTCSessionDescription

    channel = pc.createDataChannel("pm")
    parts: dict[int, str] = {}
    done = asyncio.get_running_loop().create_future()

    @channel.on("open")
    def _open():
        """Manda o pedido assim que o canal abre."""
        channel.send(json.dumps(request))

    @channel.on("message")
    def _message(raw):
        """Junta os pedaços; com todos, entrega a mensagem.

        Args:
            raw: Pedaço recebido (JSON).
        """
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
    """Produto da lista com tamanho controlado.

    Args:
        n: Id do produto.
        history: Quantos dias de histórico.
        offers: Quantas ofertas.

    Returns:
        O produto como vai na lista do celular.
    """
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
    """Lista pequena vai inteira para a caixa postal."""
    data = {"generated_at": 1, "products": [_product(1, 30, 3)]}

    assert sync.mailbox_payload(data) == {"t": "snapshot", "data": data}


def _flight(n: int, history: int, options: int) -> dict:
    """Voo da lista com tamanho controlado.

    Args:
        n: Id do voo.
        history: Quantos dias de histórico.
        options: Quantas opções de hoje.

    Returns:
        O voo como vai na lista do celular.
    """
    return {
        "id": n,
        "title": f"Cidade {n} ⇄ Lisboa",
        "options": [{"airline": f"C{i}", "price": f"{i}.00"} for i in range(options)],
        "history": [
            {"d": f"2026-11-{d:02d}", "avg": "9.00", "best": "8.00"} for d in range(history)
        ],
    }


def test_list_too_big_for_relays_goes_without_history_then_with_fewer_offers(monkeypatch):
    """Lista grande demais vai sem histórico e, se preciso, com menos ofertas e opções."""
    data = {
        "generated_at": 1,
        "products": [_product(n, 30, 10) for n in range(40)],
        "flights": [_flight(n, 30, 8) for n in range(5)],
    }

    no_history_data = {
        **data,
        "products": [{**p, "history": []} for p in data["products"]],
        "flights": [{**f, "history": []} for f in data["flights"]],
    }
    no_history_size = len(
        crypto.encrypt(b"\0" * 32, {"t": "snapshot", "data": no_history_data, "partial": True})
    )
    monkeypatch.setattr(sync, "MAILBOX_LIMIT", no_history_size - 1)
    slim = sync.mailbox_payload(data)
    assert slim["partial"] is True
    assert all(p["history"] == [] for p in slim["data"]["products"])
    assert all(len(p["offers"]) <= 3 for p in slim["data"]["products"])
    assert all(f["history"] == [] and len(f["options"]) <= 3 for f in slim["data"]["flights"])

    whole = len(crypto.encrypt(b"\0" * 32, {"t": "snapshot", "data": data}))
    monkeypatch.setattr(sync, "MAILBOX_LIMIT", whole - 1)
    no_history = sync.mailbox_payload(data)
    assert all(p["history"] == [] for p in no_history["data"]["products"])
    assert len(no_history["data"]["products"][0]["offers"]) == 10
    assert all(f["history"] == [] for f in no_history["data"]["flights"])
    assert len(no_history["data"]["flights"][0]["options"]) == 8


def test_garbage_from_a_relay_is_ignored():
    """Lixo, assinatura falsa e evento repetido vindos do relay são ignorados."""
    received = []

    async def on_event(event):
        """Registra o evento repassado.

        Args:
            event: Evento recebido.
        """
        received.append(event)

    relays = sync.Relays([], on_event)
    good = crypto.sign_event(crypto.Keys(), 1, [], "x")

    async def feed():
        """Entrega ao tratador mensagens ruins, um evento válido repetido e uma recusa."""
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
    """O celular adiciona produto por link e o PC passa a monitorá-lo."""
    searched = []
    monkeypatch.setattr(sync.discovery, "run_reserved", searched.append)

    def add_from_link(s, url, title=None):
        """Salva um produto de teste no lugar de ler o link.

        Args:
            s: Sessão do banco.
            url: Link enviado (ignorado).
            title: Nome digitado (ignorado).

        Returns:
            O resultado com o produto salvo.
        """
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
    """Link recusado responde o motivo ao celular."""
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
    """Pedido de celular não pareado é ignorado."""
    called = []
    monkeypatch.setattr(sync.adding, "add_from_link", lambda *a, **k: called.append(a))
    service.start()
    with db.new_session() as s:
        _, url = devices.start_pairing(s)
    stranger = Phone(relay, url)  # leu o QR code mas não mandou o "olá"

    stranger.signal({"t": "add", "req": "r3", "url": "https://www.kabum.com.br/produto/1"})

    with pytest.raises(AssertionError):
        wait_for(lambda: called, timeout=1.5)


def _fake_add(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """Troca a leitura do link por um cadastro de teste que anota cada chamada.

    Args:
        monkeypatch: Fixture do pytest para trocar a função.

    Returns:
        A lista de (link, nome) de cada cadastro feito.
    """
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(sync.discovery, "run_reserved", lambda product_id: None)

    def add_from_link(s: Session, url: str, title: str | None = None) -> adding.Added:
        """Salva um produto de teste no lugar de ler o link.

        Args:
            s: Sessão do banco.
            url: Link enviado.
            title: Nome digitado, se houver.

        Returns:
            O resultado com o produto salvo.
        """
        calls.append((url, title))
        product = make_product(s, title=title or f"Produto {len(calls)}")
        return adding.Added(ok=True, product_id=product.id, title=product.title)

    monkeypatch.setattr(sync.adding, "add_from_link", add_from_link)
    return calls


def _done(phone: Phone) -> dict[str, dict]:
    """Respostas que o PC deixou na caixa postal "done", por pedido.

    Args:
        phone: Celular pareado.

    Returns:
        As respostas, pelo id do pedido.
    """
    box = phone.mailbox("done") or {}
    return {r["req"]: r for r in box.get("results", [])}


def test_products_saved_on_the_phone_while_the_pc_was_off_are_added_when_it_turns_on(
    session: Session, engine: Engine, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Produtos guardados no celular com o PC desligado entram quando o PC liga."""
    calls = _fake_add(monkeypatch)
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    first = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    first.start()
    phone = _pair(first, relay)
    first.stop()  # PC desligado

    phone.queue([
        {"req": "q1", "kind": "product", "url": "https://loja.com/a", "title": None},
        {"req": "q2", "kind": "product", "url": "https://loja.com/b", "title": "Nome digitado"},
    ])  # fmt: skip
    again = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)  # PC ligado de novo
    try:
        again.start()
        done = wait_for(lambda: len(_done(phone)) == 2 and _done(phone))
    finally:
        again.stop()

    assert calls == [("https://loja.com/a", None), ("https://loja.com/b", "Nome digitado")]
    assert done["q1"]["ok"] is True and done["q2"]["title"] == "Nome digitado"


def test_the_same_request_twice_is_added_only_once(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O mesmo pedido pela fila e pelo envio direto é cadastrado uma vez só."""
    calls = _fake_add(monkeypatch)
    service.start()
    phone = _pair(service, relay)

    phone.queue([{"req": "q1", "kind": "product", "url": "https://loja.com/a", "title": None}])
    phone.signal({"t": "add", "req": "q1", "url": "https://loja.com/a"})

    wait_for(lambda: "q1" in _done(phone))
    with pytest.raises(AssertionError):
        wait_for(lambda: len(calls) > 1, timeout=1.5)
    added = [a for a in phone.answers() if a.get("t") == "added"]
    assert calls == [("https://loja.com/a", None)]
    assert added and all(a["req"] == "q1" and a["ok"] for a in added)


def test_a_request_already_answered_is_not_redone_after_the_pc_restarts(
    session: Session, engine: Engine, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pedido já respondido não é refeito quando o PC reinicia e lê a fila de novo."""
    calls = _fake_add(monkeypatch)
    monkeypatch.setattr(settings, "mobile_relays", [relay.url])
    monkeypatch.setattr(settings, "mobile_stun_servers", [])
    first = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    first.start()
    phone = _pair(first, relay)
    phone.queue([{"req": "q1", "kind": "product", "url": "https://loja.com/a", "title": None}])
    wait_for(lambda: "q1" in _done(phone))
    first.stop()

    again = sync.Sync(beat_seconds=0.3, poll_seconds=0.1)
    try:
        again.start()
        wait_for(lambda: again.subscribed_to_hellos() >= 1)
        with pytest.raises(AssertionError):
            wait_for(lambda: len(calls) > 1, timeout=1.5)
    finally:
        again.stop()


def test_a_flight_saved_on_the_phone_is_added_and_checked_by_the_pc(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Voo guardado no celular é cadastrado pelo PC, que já faz a 1ª checagem."""
    calls = _fake_add(monkeypatch)
    checked: list[int] = []
    monkeypatch.setattr(sync.flights, "check", lambda s, flight: checked.append(flight.id))
    service.start()
    phone = _pair(service, relay)
    flight = {
        "req": "v1", "kind": "flight", "origin": "São Paulo (GRU, CGH)", "destination": "Lisboa",
        "outbound": "2027-03-12", "return_date": None, "adults": 1, "children": 0, "infants": 0,
        "nonstop": False,
    }  # fmt: skip

    phone.queue([flight])

    answer = wait_for(lambda: _done(phone).get("v1"))
    assert answer["ok"] is True and answer["title"] == "São Paulo → Lisboa"
    wait_for(lambda: checked == [answer["id"]])
    assert calls == []


def test_a_flight_sent_directly_by_the_phone_is_added(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Voo mandado direto (PC ligado) também é cadastrado."""
    monkeypatch.setattr(sync.flights, "check", lambda s, flight: None)
    service.start()
    phone = _pair(service, relay)

    phone.signal({
        "t": "add", "req": "v2", "kind": "flight", "origin": "GRU", "destination": "LIS",
        "outbound": "2027-03-12", "return_date": "2027-03-20", "adults": 2,
    })  # fmt: skip

    reply = wait_for(lambda: [a for a in phone.answers() if a.get("req") == "v2"])[0]
    assert reply["ok"] is True and reply["already"] is False


def test_actions_saved_on_the_phone_are_done_by_the_pc_in_order(
    session: Session, service: sync.Sync, relay: FakeRelay
) -> None:
    """Ações guardadas no celular (pausar, lixeira, alerta) são feitas pelo PC, na ordem."""
    product = make_product(session, title="Cooktop")
    other = make_product(session, title="Fone")
    service.start()
    phone = _pair(service, relay)

    phone.queue([
        {"req": "a1", "kind": "action", "target": "product", "id": product.id, "do": "pause"},
        {"req": "a2", "kind": "action", "target": "product", "id": product.id, "do": "monitor"},
        {"req": "a3", "kind": "action", "target": "product", "id": other.id, "do": "trash"},
    ])  # fmt: skip

    done = wait_for(lambda: (d := _done(phone)) and {"a1", "a2", "a3"} <= d.keys() and d)
    assert all(done[r]["ok"] for r in ("a1", "a2", "a3"))
    assert done["a3"]["title"] == "Fone"
    session.expire_all()
    assert session.get(Product, product.id).status == ProductStatus.monitoring
    assert session.get(Product, other.id).status == ProductStatus.trashed


def test_action_sent_directly_by_the_phone_is_done(
    session: Session, service: sync.Sync, relay: FakeRelay
) -> None:
    """Ação mandada direto (PC ligado) também é feita, e o celular recebe a resposta."""
    product = make_product(session)
    service.start()
    phone = _pair(service, relay)

    phone.signal({"t": "add", "req": "a9", "kind": "action", "target": "product",
                  "id": product.id, "do": "threshold", "pct": "8"})  # fmt: skip

    reply = wait_for(lambda: [a for a in phone.answers() if a.get("req") == "a9"])[0]
    assert reply["ok"] is True
    session.expire_all()
    assert session.get(Product, product.id).alert_threshold_pct == Decimal("8")


def test_action_that_breaks_on_the_pc_gets_an_answer(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ação que quebra no PC volta com o recado de erro, sem derrubar a sincronização."""

    def boom(session: Session, item: dict) -> dict:
        """Falha como um erro inesperado do banco.

        Args:
            session: Sessão do banco.
            item: A ação.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("banco travado")

    monkeypatch.setattr(sync.actions, "apply", boom)
    service.start()
    phone = _pair(service, relay)

    phone.queue([{"req": "b1", "kind": "action", "target": "product", "id": 1, "do": "pause"}])

    answer = wait_for(lambda: _done(phone).get("b1"))
    assert answer == {"req": "b1", "ok": False, "error": "O PC não conseguiu fazer isto."}


def test_queue_signed_by_another_key_is_ignored(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fila com a etiqueta do celular mas assinada por outra chave é ignorada."""
    calls = _fake_add(monkeypatch)
    service.start()
    phone = _pair(service, relay)

    phone.queue(
        [{"req": "x1", "kind": "product", "url": "https://loja.com/a", "title": None}],
        keys=crypto.Keys(),
    )

    with pytest.raises(AssertionError):
        wait_for(lambda: calls, timeout=1.5)


def test_unknown_or_broken_queue_items_never_become_products(
    session: Session, service: sync.Sync, relay: FakeRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item de tipo desconhecido, sem id ou fila ilegível nunca vira produto."""
    calls = _fake_add(monkeypatch)
    service.start()
    phone = _pair(service, relay)
    tags = [["d", crypto.channel_tag(phone.secret, "queue")]]
    unreadable = crypto.encrypt(b"\1" * 32, {"t": "queue", "items": []})

    phone.publish(crypto.sign_event(phone.keys, devices.KIND_STORED, tags, unreadable))
    phone.queue([
        "lixo",
        {"kind": "product", "url": "https://loja.com/sem-id"},
        {"req": "h1", "kind": "hotel"},
        {"req": "p1", "kind": "product"},
    ])  # fmt: skip

    done = wait_for(lambda: len(_done(phone)) == 2 and _done(phone))
    assert done["h1"]["retry"] is True and "Atualize" in done["h1"]["error"]
    assert done["p1"]["retry"] is True  # produto sem link
    assert calls == []


def test_changing_the_subscription_never_leaves_a_gap() -> None:
    """Trocar a assinatura abre a nova antes de fechar a velha: nada chega no meio e se perde."""

    class Socket:
        """Conexão de mentira que anota o que foi enviado.

        Attributes:
            sent: Mensagens enviadas, já lidas do JSON.
        """

        def __init__(self) -> None:
            """Começa sem nada enviado."""
            self.sent: list[list] = []

        async def send(self, raw: str) -> None:
            """Anota a mensagem.

            Args:
                raw: Mensagem em JSON.
            """
            self.sent.append(json.loads(raw))

    async def change() -> list[list]:
        """Assina, troca a assinatura duas vezes e devolve o que foi enviado.

        Returns:
            As mensagens enviadas ao relay.
        """
        relays = sync.Relays(["r"], on_event=None)
        ws = Socket()
        relays.sockets["r"] = ws
        relays.filters = [{"kinds": [1]}]
        await relays._subscribe(ws)
        await relays.resubscribe()
        await relays.resubscribe()
        return ws.sent

    sent = asyncio.run(change())

    kinds = [(m[0], m[1]) for m in sent]
    first, second, third = kinds[0][1], kinds[1][1], kinds[3][1]
    assert kinds == [
        ("REQ", first), ("REQ", second), ("CLOSE", first), ("REQ", third), ("CLOSE", second),
    ]  # fmt: skip
    assert len({first, second, third}) == 3
