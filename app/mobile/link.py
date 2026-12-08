"""Este PC usando outro como principal ("Outro PC" no menu).

Com o código de conexão que o principal mostra em Aparelhos, este PC se apresenta a ele (o mesmo
"olá" do celular, dizendo que é um PC), abre a conexão direta (WebRTC, combinada pelos relays
Nostr, tudo cifrado com a chave do código) e passa a pedir as páginas por ela. A janela daqui
continua abrindo 127.0.0.1; quem decide o que vai para o principal é app/web/link.py.

A ligação fica guardada em `pc_principal.json` na pasta de dados: fechar e abrir o app mantém.
"Desconectar" apaga o arquivo e este PC volta a mostrar os próprios dados.
"""

import asyncio
import contextlib
import itertools
import json
import logging
import socket
import threading
import time
from pathlib import Path

from app.config import settings
from app.mobile import crypto, devices, tunnel
from app.mobile.devices import CODE_PREFIX
from app.mobile.sync import PAGE_TIMEOUT, Relays, _finish

log = logging.getLogger(__name__)

CONFIG_NAME = "pc_principal.json"
ANSWER_SECONDS = 10  # o principal responde ao pedido de conexão em segundos, se estiver ligado
OPEN_SECONDS = 15
RETRY_MAX = 30


class InvalidCode(ValueError):
    """Não é um código de conexão do Price Monitor."""


class Unavailable(RuntimeError):
    """O PC principal não respondeu (desligado, app fechado ou sem internet)."""


class Removed(Unavailable):
    """O principal removeu este PC em Aparelhos."""


def parse_code(code: str) -> dict:
    """Aceita o código (PM1-...) ou o link do QR code do celular (...#p=...)."""
    text = (code or "").strip()
    if "#p=" in text:
        blob = text.split("#p=", 1)[1]
    elif text.upper().startswith(CODE_PREFIX):
        blob = text[len(CODE_PREFIX) :]
    else:
        raise InvalidCode("Código inválido")
    try:
        data = json.loads(crypto.unb64url(blob))
        assert data.get("v") == 1
        assert len(bytes.fromhex(data["pc"])) == 32
        assert len(crypto.unb64url(data["k"])) == 32
        relays = [r for r in data["r"] if isinstance(r, str) and r.startswith(("ws://", "wss://"))]
        assert relays
    except Exception as exc:
        raise InvalidCode("Código inválido") from exc
    return {"pc": data["pc"], "k": data["k"], "r": relays, "n": str(data.get("n") or "")[:40]}


def computer_name() -> str:
    return (socket.gethostname() or "Outro PC")[: devices.NAME_MAX]


class Link:
    def __init__(self, config_file: Path | None = None):
        self._config_file = config_file
        self.state = "off"  # off · connecting · connected · offline · removed
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.config: dict | None = None
        self.peer = None
        self.channel = None
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._answer: asyncio.Future | None = None
        self._ready = threading.Event()

    # ---------------------------------------------------------------- chamado de outras threads

    @property
    def config_file(self) -> Path:
        return self._config_file or settings.data_dir / CONFIG_NAME

    @property
    def active(self) -> bool:
        return self.config_file.exists()

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _load(self) -> dict | None:
        try:
            return json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def status(self) -> dict:
        config = self.config or self._load() or {}
        return {
            "state": self.state if self.active else "off",
            "server_name": config.get("n") or "PC principal",
            "name": config.get("name") or "",
            "active": self.active,
        }

    def connect(self, code: str, name: str) -> None:
        data = parse_code(code)
        self.stop()
        config = {**data, "me": crypto.Keys().secret_hex, "name": name[: devices.NAME_MAX]}
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(json.dumps(config), encoding="utf-8")
        log.info("Usando outro PC como principal: %s", data["n"] or data["pc"][:8])
        self.start()

    def disconnect(self) -> None:
        self.stop()
        with contextlib.suppress(FileNotFoundError):
            self.config_file.unlink()
        self.config = None
        self.state = "off"
        log.info("Desconectado do PC principal: de volta aos dados deste PC")

    def start(self) -> None:
        if self.running:
            return
        self.config = self._load()
        if self.config is None:
            return
        self.state = "connecting"
        self._ready.clear()
        self.thread = threading.Thread(target=self._run, name="pc-link", daemon=True)
        self.thread.start()
        self._ready.wait(5)

    def stop(self) -> None:
        if not self.running or self.loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(self._shutdown(), self.loop)
        with contextlib.suppress(Exception):
            future.result(10)
        self.thread.join(10)
        self.thread = None

    async def fetch(
        self,
        method: str,
        path: str,
        headers: dict | None = None,
        body: bytes = b"",
        connect_timeout: float = 30,
        timeout: float = PAGE_TIMEOUT + 10,
    ) -> tunnel.Reply:
        """Pede uma página ao principal. Pode ser chamado de qualquer loop asyncio."""
        if not self.running:
            self.start()
        if not self.running or self.loop is None:
            raise Unavailable("Nenhum PC principal configurado")
        payload = tunnel.request_payload(method, path, headers or {}, body)
        future = asyncio.run_coroutine_threadsafe(
            self._fetch(payload, connect_timeout, timeout), self.loop
        )
        return await asyncio.wrap_future(future)

    # ---------------------------------------------------------------- dentro do loop

    def _run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.keys = crypto.Keys(self.config["me"])
        self.secret = crypto.unb64url(self.config["k"])
        self._kick = asyncio.Event()
        self._lost = asyncio.Event()
        self._open = asyncio.Event()
        self.relays = Relays(list(self.config["r"]), self._on_event)
        self.relays.filters = [
            {
                "kinds": [devices.KIND_SIGNAL],
                "#p": [self.keys.public],
                "authors": [self.config["pc"]],
                "since": int(time.time()) - 60,
            }
        ]
        self._tasks = [
            self.loop.create_task(self.relays.run()),
            self.loop.create_task(self._keeper()),
        ]
        self._ready.set()
        with contextlib.suppress(asyncio.CancelledError):
            self.loop.run_until_complete(asyncio.gather(*self._tasks))
        _finish(self.loop)

    async def _shutdown(self) -> None:
        await self._drop()
        for task in self._tasks:
            task.cancel()

    async def _keeper(self) -> None:
        """Mantém a conexão direta aberta; caiu, abre de novo (esperando mais a cada falha)."""
        delay = 2.0
        while True:
            try:
                await self._open_channel()
                self.state = "connected"
                delay = 2.0
                self._lost.clear()
                await self._lost.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.info("PC principal não respondeu (%s); nova tentativa em %.0fs", exc, delay)
                await self._drop()
                if self.state != "removed":
                    self.state = "offline"
                self._kick.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._kick.wait(), delay)
                delay = min(delay * 2, RETRY_MAX)

    async def _publish(self, kind: int, tags: list, payload: dict) -> None:
        content = crypto.encrypt(self.secret, payload)
        await self.relays.publish(crypto.sign_event(self.keys, kind, tags, content))

    async def _open_channel(self) -> None:
        from aiortc import (
            RTCConfiguration,
            RTCIceServer,
            RTCPeerConnection,
            RTCSessionDescription,
        )

        deadline = time.monotonic() + OPEN_SECONDS
        while not self.relays.sockets:
            if time.monotonic() > deadline:
                raise Unavailable("nenhum servidor de conexão no ar")
            await asyncio.sleep(0.1)
        hello = {"t": "hello", "name": self.config["name"], "kind": "pc"}
        await self._publish(
            devices.KIND_STORED, [["d", crypto.channel_tag(self.secret, "hello")]], hello
        )

        servers = [RTCIceServer(url) for url in settings.mobile_stun_servers]
        peer = RTCPeerConnection(RTCConfiguration(servers))
        self.peer = peer
        channel = peer.createDataChannel("pm")
        joiner = tunnel.Joiner()
        self._open.clear()

        @channel.on("open")
        def _opened():
            self._open.set()

        @channel.on("message")
        def _message(raw):
            whole = joiner.add(raw)
            if whole is None:
                return
            request_id, reply = whole
            waiter = self._waiting.pop(request_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(reply)

        @channel.on("close")
        def _closed():
            if self.peer is peer:
                self._lose()

        @peer.on("connectionstatechange")
        async def _state():
            if peer.connectionState in ("failed", "closed") and self.peer is peer:
                self._lose()

        await peer.setLocalDescription(await peer.createOffer())
        self._answer = asyncio.get_running_loop().create_future()
        await self._publish(
            devices.KIND_SIGNAL,
            [["p", self.config["pc"]]],
            {"t": "offer", "sdp": peer.localDescription.sdp},
        )
        sdp = await asyncio.wait_for(self._answer, ANSWER_SECONDS)
        await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="answer"))
        await asyncio.wait_for(self._open.wait(), OPEN_SECONDS)
        self.channel = channel

    def _lose(self) -> None:
        self.channel = None
        for waiter in self._waiting.values():
            if not waiter.done():
                waiter.set_exception(Unavailable("conexão com o PC principal caiu"))
        self._waiting.clear()
        self._lost.set()

    async def _drop(self) -> None:
        peer, self.peer = self.peer, None
        self.channel = None
        if peer is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(peer.close(), 5)

    async def _on_event(self, event: dict) -> None:
        if event.get("pubkey") != self.config["pc"] or event.get("kind") != devices.KIND_SIGNAL:
            return
        try:
            message = crypto.decrypt(self.secret, event["content"])
        except crypto.DecryptError:
            return
        answer = self._answer
        if message.get("t") == "answer" and answer is not None and not answer.done():
            answer.set_result(message.get("sdp"))

    async def _fetch(self, payload: dict, connect_timeout: float, timeout: float):
        if self.channel is None:
            self._kick.set()
            deadline = time.monotonic() + connect_timeout
            while self.channel is None:
                if self.state == "removed":
                    raise Removed()
                if time.monotonic() > deadline:
                    if self.state != "removed":
                        self.state = "offline"
                    raise Unavailable("PC principal não respondeu")
                await asyncio.sleep(0.05)
        request_id = next(self._ids)
        waiter = asyncio.get_running_loop().create_future()
        self._waiting[request_id] = waiter
        for frame in tunnel.frames("http", request_id, payload):
            self.channel.send(frame)
        try:
            reply = await asyncio.wait_for(waiter, timeout)
        except TimeoutError as exc:
            self._waiting.pop(request_id, None)
            raise Unavailable("PC principal demorou demais para responder") from exc
        if reply.get("s") == 401:
            self.state = "removed"
            await self._drop()
            self._lose()
            raise Removed()
        return tunnel.Reply.from_payload(reply)


service = Link()
