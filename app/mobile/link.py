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
    """Lê o código de conexão (PM1-...) ou o link do QR code do celular (...#p=...).

    Args:
        code: Código ou link colado.

    Returns:
        A chave pública do principal ("pc"), a chave do aparelho ("k"), os relays ("r") e o
        nome do principal ("n").

    Raises:
        InvalidCode: Não é um código de conexão do Price Monitor.
    """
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
    """Nome deste computador, usado quando a pessoa não digita outro.

    Returns:
        O nome da máquina, cortado no tamanho máximo de um aparelho.
    """
    return (socket.gethostname() or "Outro PC")[: devices.NAME_MAX]


class Link:
    """Ligação deste PC com o principal: conexão direta numa thread com loop asyncio próprio.

    Attributes:
        state: "off", "connecting", "connected", "offline" ou "removed".
        loop: Loop asyncio da thread da ligação.
        thread: Thread da ligação.
        config: Ligação salva (código, chaves deste PC e nome).
        peer: Conexão WebRTC com o principal.
        channel: Canal de dados aberto; None enquanto não abre.
    """

    def __init__(self, config_file: Path | None = None):
        """Prepara a ligação, ainda parada.

        Args:
            config_file: Arquivo da ligação; padrão: `pc_principal.json` na pasta de dados.
        """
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
        """Arquivo onde a ligação fica salva."""
        return self._config_file or settings.data_dir / CONFIG_NAME

    @property
    def active(self) -> bool:
        """Se este PC está ligado a um principal (há ligação salva)."""
        return self.config_file.exists()

    @property
    def running(self) -> bool:
        """Se a thread da ligação está rodando."""
        return self.thread is not None and self.thread.is_alive()

    def _load(self) -> dict | None:
        """Lê a ligação salva.

        Returns:
            A ligação, ou None se não há arquivo ou ele está estragado.
        """
        try:
            return json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def status(self) -> dict:
        """Situação da ligação, para as telas.

        Returns:
            O estado, o nome do principal, o nome deste PC e se há ligação salva.
        """
        config = self.config or self._load() or {}
        return {
            "state": self.state if self.active else "off",
            "server_name": config.get("n") or "PC principal",
            "name": config.get("name") or "",
            "active": self.active,
        }

    def connect(self, code: str, name: str) -> None:
        """Salva a ligação com o principal do código e começa a conectar.

        Args:
            code: Código de conexão ou link do QR code.
            name: Nome com que este PC aparece no principal.

        Raises:
            InvalidCode: O código não vale.
        """
        data = parse_code(code)
        self.stop()
        config = {**data, "me": crypto.Keys().secret_hex, "name": name[: devices.NAME_MAX]}
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(json.dumps(config), encoding="utf-8")
        log.info("Usando outro PC como principal: %s", data["n"] or data["pc"][:8])
        self.start()

    def disconnect(self) -> None:
        """Para a ligação e apaga o arquivo: este PC volta a mostrar os próprios dados."""
        self.stop()
        with contextlib.suppress(FileNotFoundError):
            self.config_file.unlink()
        self.config = None
        self.state = "off"
        log.info("Desconectado do PC principal: de volta aos dados deste PC")

    def start(self) -> None:
        """Liga a conexão numa thread própria; se já está ligada ou não há ligação salva, nada."""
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
        """Fecha a conexão, cancela as tarefas e espera a thread terminar."""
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
        """Pede uma página ao principal. Pode ser chamado de qualquer loop asyncio.

        Args:
            method: Método HTTP.
            path: Caminho com a query string.
            headers: Cabeçalhos do pedido.
            body: Corpo do pedido.
            connect_timeout: Segundos esperando a conexão abrir.
            timeout: Segundos esperando a resposta.

        Returns:
            A resposta do principal.

        Raises:
            Unavailable: Não há principal configurado ou ele não respondeu.
            Removed: O principal removeu este PC.
        """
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
        """Corpo da thread: prepara as chaves e os relays e roda o loop até o fim."""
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
        """Fecha a conexão direta e cancela as tarefas do loop."""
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
        """Publica nos relays um evento cifrado com a chave do código.

        Args:
            kind: Tipo do evento Nostr.
            tags: Tags do evento.
            payload: Conteúdo, antes de cifrar.
        """
        content = crypto.encrypt(self.secret, payload)
        await self.relays.publish(crypto.sign_event(self.keys, kind, tags, content))

    async def _open_channel(self) -> None:
        """Abre a conexão direta com o principal.

        Manda o "olá" (dizendo que é um PC) e a oferta WebRTC pelos relays, espera a resposta e o
        canal abrir.

        Raises:
            Unavailable: Nenhum relay no ar.
            TimeoutError: O principal não respondeu ou o canal não abriu a tempo.
        """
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
            """Avisa que o canal abriu."""
            self._open.set()

        @channel.on("message")
        def _message(raw):
            """Entrega a resposta completa a quem pediu.

            Args:
                raw: Pedaço recebido.
            """
            whole = joiner.add(raw)
            if whole is None:
                return
            request_id, reply = whole
            waiter = self._waiting.pop(request_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(reply)

        @channel.on("close")
        def _closed():
            """Canal fechou: a conexão caiu."""
            if self.peer is peer:
                self._lose()

        @peer.on("connectionstatechange")
        async def _state():
            """Conexão falhou ou fechou: a conexão caiu."""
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
        """Marca a conexão como caída: os pedidos em espera falham e o `_keeper` reabre."""
        self.channel = None
        for waiter in self._waiting.values():
            if not waiter.done():
                waiter.set_exception(Unavailable("conexão com o PC principal caiu"))
        self._waiting.clear()
        self._lost.set()

    async def _drop(self) -> None:
        """Fecha a conexão WebRTC atual, se houver."""
        peer, self.peer = self.peer, None
        self.channel = None
        if peer is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(peer.close(), 5)

    async def _on_event(self, event: dict) -> None:
        """Recebe dos relays a resposta do principal à oferta WebRTC.

        Args:
            event: Evento Nostr recebido.
        """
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
        """Manda o pedido pelo canal e espera a resposta, dentro do loop da ligação.

        Args:
            payload: Pedido montado por `tunnel.request_payload`.
            connect_timeout: Segundos esperando a conexão abrir.
            timeout: Segundos esperando a resposta.

        Returns:
            A resposta do principal.

        Raises:
            Unavailable: O principal não respondeu a tempo.
            Removed: O principal removeu este PC.
        """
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
