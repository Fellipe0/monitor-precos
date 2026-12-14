"""Sincronização com os celulares pareados, enquanto o app do PC está aberto.

Roda numa thread própria, com o seu loop asyncio, e conversa com os relays Nostr públicos:

- **Caixa postal**: para cada celular, a lista cifrada com a chave dele, num evento que o relay
  guarda. Republicada quando muda (o banco é olhado a cada `poll_seconds`).
- **Sinal de vida**: a cada `beat_seconds`, um evento pequeno com a hora. Parado há mais de
  alguns minutos, o celular avisa que o PC está desligado ou com o app fechado.
- **Conexão direta**: o celular pede (evento efêmero com a oferta WebRTC), o PC responde e manda
  a lista pelo canal de dados, em pedaços.
- **Olá**: o celular que leu o QR code se apresenta; é aí que o pareamento termina.
- **Fila do celular**: o que foi cadastrado no celular com o PC desligado fica num evento
  guardado nos relays. O PC lê ao ligar (sem o celular precisar estar aberto), cadastra uma
  vez só cada pedido (app/mobile/requests.py) e deixa as respostas na caixa "done".
- **Outro PC**: pareado com o mesmo código, abre a conexão direta e pede as páginas deste PC
  (app/mobile/tunnel.py); cada pedido passa pelo app daqui como se viesse da própria janela.

Falha de rede nunca derruba o app: relay fora do ar é tentado de novo com espera crescente.
"""

import asyncio
import contextlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import httpx
import websockets

from app import db
from app.config import LOCAL_HOSTS, settings
from app.mobile import actions, crypto, devices, requests, snapshot, tunnel
from app.services import adding, discovery, flights

log = logging.getLogger(__name__)

BEAT_SECONDS = 5 * 60
POLL_SECONDS = 60
REPUBLISH_SECONDS = 6 * 3600  # caixa postal sem mudança: renovada para os relays não a perderem
CHUNK = 16_000  # pedaço do canal direto (o Safari aceita mensagens de até 64 KB)
MAILBOX_LIMIT = 60_000  # bytes de conteúdo por evento: alguns relays recusam mais que isso
PAGE_TIMEOUT = 180  # "Adicionar" lê a página da loja: pode demorar
# Do PC principal, não de quem usa de longe: a atualização dele, o diagnóstico e a ligação dele
# com outro PC.
NOT_FOR_OTHER_PCS = ("/update", "/debug", "/client")
UNKNOWN_REQUEST = (
    "Este PC não reconhece este cadastro. Atualize o Price Monitor no PC; o pedido fica "
    "guardado no celular até lá."
)


def mailbox_payload(data: dict) -> dict:
    """A lista para a caixa postal, enxugada se passar do tamanho que os relays aceitam.

    Primeiro tira o histórico dos gráficos (produtos e voos); se ainda passar, deixa só as 3
    ofertas mais baratas de cada produto e as 3 opções mais baratas de cada voo.

    Args:
        data: Lista montada por snapshot.build().

    Returns:
        O conteúdo da caixa postal; "partial" indica que foi enxugado.
    """
    payload = {"t": "snapshot", "data": data}
    if len(crypto.encrypt(b"\0" * 32, payload)) <= MAILBOX_LIMIT:
        return payload
    slim = {
        **data,
        "products": [{**p, "history": []} for p in data["products"]],
        "flights": [{**f, "history": []} for f in data.get("flights", [])],
    }
    payload = {"t": "snapshot", "data": slim, "partial": True}
    if len(crypto.encrypt(b"\0" * 32, payload)) <= MAILBOX_LIMIT:
        return payload
    slim["products"] = [{**p, "offers": p["offers"][:3]} for p in slim["products"]]
    slim["flights"] = [{**f, "options": f["options"][:3]} for f in slim["flights"]]
    return payload


@dataclass
class Phone:
    """O que a sincronização precisa de um celular pareado, fora da sessão do banco.

    Attributes:
        name: Nome do celular.
        pubkey: Chave pública Nostr do celular.
        secret: Chave do aparelho (32 bytes).
        kind: "phone" ou "pc".
        device_id: Id do aparelho no banco.
    """

    name: str
    pubkey: str
    secret: bytes
    kind: str = "phone"
    device_id: int | None = None


class Relays:
    """Conexões com os relays. Cada uma se mantém sozinha.

    Publicar vai para as conexões que estão de pé.

    Attributes:
        urls: Endereços dos relays.
        on_event: Corrotina chamada para cada evento novo e com assinatura válida.
        sockets: Conexões abertas, por endereço.
        filters: Filtros da assinatura (REQ) em cada relay.
        seen: Ids de eventos já tratados (o mesmo evento chega de vários relays).
        sub_id: Id da assinatura atual.
    """

    def __init__(self, urls: list[str], on_event):
        """Prepara as conexões, sem abrir nenhuma.

        Args:
            urls: Endereços dos relays.
            on_event: Corrotina chamada para cada evento novo.
        """
        self.urls = urls
        self.on_event = on_event
        self.sockets: dict[str, websockets.ClientConnection] = {}
        self.filters: list[dict] = []
        self.seen: set[str] = set()
        self.sub_id = "pm"  # id da assinatura atual (muda a cada troca de filtros)
        self._subs = 0

    async def run(self) -> None:
        """Mantém todas as conexões, até ser cancelado."""
        await asyncio.gather(*(self._keep(url) for url in self.urls))

    async def _keep(self, url: str) -> None:
        """Mantém a conexão com um relay, reconectando com espera crescente (até 5 min).

        Args:
            url: Endereço do relay.

        Raises:
            asyncio.CancelledError: A sincronização foi desligada.
        """
        delay = 1.0
        while True:
            try:
                async with websockets.connect(url, open_timeout=10, ping_interval=30) as ws:
                    self.sockets[url] = ws
                    delay = 1.0
                    await self._subscribe(ws)
                    async for raw in ws:
                        await self._handle(url, raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.debug("Relay %s indisponível (%s); nova tentativa em %.0fs", url, exc, delay)
            self.sockets.pop(url, None)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    async def _subscribe(self, ws) -> None:
        """Envia a assinatura (REQ) com os filtros atuais.

        Args:
            ws: Conexão com o relay.
        """
        await ws.send(json.dumps(["REQ", self.sub_id, *self.filters]))

    async def resubscribe(self) -> None:
        """Troca a assinatura em todos os relays conectados pelos filtros atuais.

        A nova abre antes de a velha fechar: um pedido do celular que chega no meio da troca
        (efêmero, o relay não guarda) não se perde. Repetido nas duas, conta uma vez (`seen`).
        """
        old = self.sub_id
        self._subs += 1
        self.sub_id = f"pm{self._subs}"
        for ws in list(self.sockets.values()):
            with contextlib.suppress(Exception):
                await self._subscribe(ws)
                await ws.send(json.dumps(["CLOSE", old]))

    async def _handle(self, url: str, raw) -> None:
        """Trata uma mensagem do relay: repassa eventos novos e registra recusas.

        Args:
            url: Endereço do relay.
            raw: Mensagem recebida (JSON).
        """
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if msg[0] == "EVENT" and len(msg) == 3 and isinstance(msg[2], dict):
            event = msg[2]
            if event.get("id") in self.seen or not crypto.verify_event(event):
                return
            self.seen.add(event["id"])
            if len(self.seen) > 5000:
                self.seen.clear()
            await self.on_event(event)
        elif msg[0] == "OK" and len(msg) > 2 and not msg[2]:
            log.info("Relay %s recusou um evento: %s", url, msg[3] if len(msg) > 3 else "")

    async def publish(self, event: dict) -> int:
        """Publica o evento em todos os relays conectados.

        Args:
            event: Evento Nostr assinado.

        Returns:
            Em quantos relays o envio deu certo.
        """
        sent = 0
        for ws in list(self.sockets.values()):
            with contextlib.suppress(Exception):
                await ws.send(json.dumps(["EVENT", event]))
                sent += 1
        return sent


class Sync:
    """Sincronização com os celulares, numa thread com loop asyncio próprio.

    Attributes:
        beat_seconds: Intervalo do sinal de vida.
        poll_seconds: Intervalo para olhar se a lista mudou.
        loop: Loop asyncio da thread.
        thread: Thread da sincronização.
        relays: Conexões com os relays.
        identity: Identidade do PC.
        peers: Conexões WebRTC abertas.
    """

    def __init__(self, beat_seconds: float = BEAT_SECONDS, poll_seconds: float = POLL_SECONDS):
        """Prepara a sincronização, sem ligar.

        Args:
            beat_seconds: Intervalo do sinal de vida.
            poll_seconds: Intervalo para olhar se a lista mudou.
        """
        self.beat_seconds = beat_seconds
        self.poll_seconds = poll_seconds
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.relays: Relays | None = None
        self.identity: devices.Identity | None = None
        self.peers: set = set()
        self._published: dict[int, tuple[str, float]] = {}  # aparelho → (digest, quando)
        self._last_beat = 0.0
        self._queue_tags: dict[str, int] = {}  # etiqueta da fila → aparelho
        self._working: set[tuple[int, str]] = set()  # pedidos sendo atendidos agora
        self._wake: asyncio.Event | None = None
        self._ready = threading.Event()
        # Para onde vão as páginas pedidas por outro PC: o servidor deste app (nos testes, o
        # app direto, sem rede).
        self.http_transport: httpx.AsyncBaseTransport | None = None

    # ---------------------------------------------------------------- chamado de outras threads

    @property
    def running(self) -> bool:
        """Se a thread da sincronização está rodando."""
        return self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        """Liga a sincronização numa thread própria; se já está ligada, não faz nada."""
        if self.running:
            return
        with db.new_session() as session:
            self.identity = devices.identity(session)
        self._ready.clear()
        self.thread = threading.Thread(target=self._run, name="mobile-sync", daemon=True)
        self.thread.start()
        self._ready.wait(5)
        log.info("Sincronização com o celular ligada (%d relays)", len(settings.mobile_relays))

    def stop(self) -> None:
        """Fecha as conexões diretas, cancela as tarefas e espera a thread terminar."""
        if not self.running or self.loop is None:
            return
        loop = self.loop
        future = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        with contextlib.suppress(Exception):
            future.result(10)
        self.thread.join(10)
        self.thread = None

    def refresh(self) -> None:
        """Aparelhos mudaram (pareamento novo ou removido): refaz os filtros e publica já."""
        if self.running and self.loop is not None:
            self.loop.call_soon_threadsafe(self._poke)

    def subscribed_to_hellos(self) -> int:
        """Quantas etiquetas de "olá" estão assinadas nos relays.

        Returns:
            O número de etiquetas, ou 0 sem relay conectado.
        """
        if not self.relays or not self.relays.filters:
            return 0
        return len(self.relays.filters[0].get("#d", [])) if self.relays.sockets else 0

    def status(self) -> dict:
        """Estado da sincronização para a tela Aparelhos.

        Returns:
            Se está rodando e quantos relays estão conectados do total.
        """
        connected = len(self.relays.sockets) if self.relays else 0
        return {
            "running": self.running,
            "relays_connected": connected,
            "relays_total": len(settings.mobile_relays),
        }

    # ---------------------------------------------------------------- dentro do loop

    def _run(self) -> None:
        """Corpo da thread: cria o loop, conecta aos relays e publica até ser desligado."""
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._wake = asyncio.Event()
        self.relays = Relays(list(settings.mobile_relays), self._on_event)
        self._update_filters()
        self._tasks = [
            self.loop.create_task(self.relays.run()),
            self.loop.create_task(self._publisher()),
        ]
        self._ready.set()
        with contextlib.suppress(asyncio.CancelledError):
            self.loop.run_until_complete(asyncio.gather(*self._tasks))
        _finish(self.loop)

    async def _shutdown(self) -> None:
        """Fecha as conexões diretas e cancela as tarefas do loop."""
        for peer in list(self.peers):
            with contextlib.suppress(Exception):
                await peer.close()
        for task in self._tasks:
            task.cancel()

    def _poke(self) -> None:
        """Refaz os filtros, renova a assinatura e acorda o publicador."""
        self._update_filters()
        asyncio.ensure_future(self.relays.resubscribe())
        self._wake.set()

    def _update_filters(self) -> None:
        """Monta os filtros: "olás" dos aparelhos conhecidos e sinais para o PC."""
        with db.new_session() as session:
            known = devices.paired(session) + devices.waiting(session)
            hello_tags = [crypto.channel_tag(devices.secret_of(d), "hello") for d in known]
            self._queue_tags = {
                crypto.channel_tag(devices.secret_of(d), "queue"): d.id
                for d in devices.phones(session)
            }
        self.relays.filters = [
            {"kinds": [devices.KIND_STORED], "#d": hello_tags or ["pm-none"]},
            {
                "kinds": [devices.KIND_SIGNAL],
                "#p": [self.identity.keys.public],
                "since": int(time.time()) - 60,
            },
            {"kinds": [devices.KIND_STORED], "#d": list(self._queue_tags) or ["pm-none"]},
        ]

    async def _publisher(self) -> None:
        """Publica o que estiver pendente a cada `poll_seconds` ou quando acordado.

        Erros inesperados vão para o log sem parar a sincronização.
        """
        while True:
            try:
                await self._publish_due()
            except Exception:  # erro inesperado não para a sincronização
                log.exception("Falha ao publicar para o celular")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.poll_seconds)
            self._wake.clear()

    async def _publish_due(self) -> None:
        """Publica a lista de cada celular, se mudou, e o sinal de vida, se é hora.

        A caixa postal sem mudança é renovada a cada 6 horas para os relays não a perderem.
        """
        if not self.relays.sockets:
            return
        with db.new_session() as session:
            devices.purge_expired(session)
            requests.purge(session)
            phones = [(d.id, devices.secret_of(d)) for d in devices.phones(session)]
            data = snapshot.build(session) if phones else None
        now = time.time()
        beat = now - self._last_beat >= self.beat_seconds
        current = {device_id for device_id, _ in phones}
        self._published = {k: v for k, v in self._published.items() if k in current}
        if not phones:
            return
        digest = snapshot.digest(data)
        payload = None
        for device_id, secret in phones:
            last = self._published.get(device_id)
            if last is None or last[0] != digest or now - last[1] > REPUBLISH_SECONDS:
                payload = payload or mailbox_payload(data)
                await self._store(secret, "snapshot", payload)
                self._published[device_id] = (digest, now)
            if beat:
                await self._store(secret, "beat", {"t": "beat", "at": now})
        if beat:
            self._last_beat = now

    async def _store(self, secret: bytes, purpose: str, payload: dict) -> None:
        """Publica um evento guardado (caixa postal ou sinal de vida) para um celular.

        Args:
            secret: Chave do aparelho.
            purpose: Caixa a usar ("snapshot", "beat" ou "done").
            payload: Conteúdo, cifrado antes de publicar.
        """
        tags = [["d", crypto.channel_tag(secret, purpose)]]
        content = crypto.encrypt(secret, payload)
        await self.relays.publish(
            crypto.sign_event(self.identity.keys, devices.KIND_STORED, tags, content)
        )

    async def _send(self, phone: "Phone", payload: dict) -> None:
        """Manda uma mensagem efêmera, cifrada, para um celular.

        Args:
            phone: Celular de destino.
            payload: Conteúdo, cifrado antes de publicar.
        """
        content = crypto.encrypt(phone.secret, payload)
        tags = [["p", phone.pubkey]]
        await self.relays.publish(
            crypto.sign_event(self.identity.keys, devices.KIND_SIGNAL, tags, content)
        )

    async def _on_event(self, event: dict) -> None:
        """Trata um evento vindo dos relays.

        Evento guardado: "olá" de celular (pareamento) ou a fila do celular. Evento efêmero
        de celular pareado: pedido de adicionar produto ou oferta de conexão direta.

        Args:
            event: Evento Nostr com assinatura válida.
        """
        if event["kind"] == devices.KIND_STORED:
            tag = next((t[1] for t in event.get("tags", []) if len(t) > 1 and t[0] == "d"), None)
            if tag in self._queue_tags:
                asyncio.ensure_future(self._take_queue(self._queue_tags[tag], event))
                return
            with db.new_session() as session:
                device = devices.accept_hello(session, event)
                device_id = device.id if device is not None else None
            if device_id is not None:
                self._published.pop(device_id, None)  # recém-pareado: manda a lista já
                self._poke()  # e passa a ouvir a fila dele
            return
        if event["kind"] != devices.KIND_SIGNAL:
            return
        with db.new_session() as session:
            device = devices.by_pubkey(session, event["pubkey"])
            if device is None:
                return
            phone = Phone(
                device.name, device.pubkey, devices.secret_of(device), device.kind, device.id
            )
            try:
                message = crypto.decrypt(phone.secret, event["content"])
            except crypto.DecryptError:
                return
            devices.seen(session, phone.pubkey)
        if message.get("t") == "add" and message.get("kind") in ("flight", "action"):
            asyncio.ensure_future(self._request(phone, message.get("req"), message))
        elif message.get("t") == "add" and isinstance(message.get("url"), str):
            item = {"kind": "product", "url": message["url"], "title": message.get("title")}
            asyncio.ensure_future(self._request(phone, message.get("req"), item))
        elif message.get("t") == "offer" and isinstance(message.get("sdp"), str):
            try:
                await self._answer(phone, message["sdp"])
            except Exception as exc:
                log.info("Conexão direta com %s não abriu: %s", phone.name, exc)

    async def _take_queue(self, device_id: int, event: dict) -> None:
        """Atende a fila do celular: o que foi cadastrado lá enquanto o PC estava desligado.

        Só vale a fila assinada pelo próprio celular. Os pedidos são atendidos um por vez,
        na ordem em que foram cadastrados.

        Args:
            device_id: Aparelho dono da etiqueta da fila.
            event: Evento guardado com a fila cifrada.
        """
        with db.new_session() as session:
            device = session.get(devices.MobileDevice, device_id)
            if device is None or device.pubkey != event["pubkey"]:
                return
            phone = Phone(
                device.name, device.pubkey, devices.secret_of(device), device.kind, device.id
            )
        try:
            message = crypto.decrypt(phone.secret, event["content"])
        except crypto.DecryptError:
            return
        items = message.get("items") if message.get("t") == "queue" else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("req"), str):
                await self._request(phone, item["req"], item)

    async def _request(self, phone: "Phone", req: str | None, item: dict) -> None:
        """Atende um cadastro do celular (pela fila ou direto) e responde.

        O mesmo pedido chegando de novo não é cadastrado outra vez: a resposta guardada é
        repetida. Depois de responder, a caixa "done" do celular é atualizada e a lista nova
        sai em seguida.

        Args:
            phone: Celular que pediu.
            req: Id do pedido; sem id (versão antiga do celular), nada é guardado.
            item: O pedido: "kind" ("product", "flight" ou "action") e os campos dele.
        """
        key = (phone.device_id, req) if isinstance(req, str) else None
        if key is not None and key in self._working:
            return  # o mesmo pedido já está sendo atendido (chegou pela fila e direto)
        if key is not None:
            self._working.add(key)
        try:
            answer = None
            if key is not None:
                with db.new_session() as session:
                    answer = requests.answer_of(session, phone.device_id, req)
            if answer is None:
                answer = await self._fulfil(phone, item)
                if key is not None:
                    with db.new_session() as session:
                        requests.record(session, phone.device_id, req, answer)
            await self._send(phone, {"t": "added", "req": req, **answer})
            if key is not None:
                with db.new_session() as session:
                    done = requests.recent(session, phone.device_id)
                await self._store(phone.secret, "done", {"t": "done", "results": done})
            self._wake.set()
        finally:
            if key is not None:
                self._working.discard(key)

    async def _fulfil(self, phone: "Phone", item: dict) -> dict:
        """Faz o cadastro pedido pelo celular.

        Produto: o PC lê o link (rede, em outra thread) e salva; a busca nas outras lojas roda
        em segundo plano. Voo: salva como o formulário da aba Voos e faz a 1ª checagem em
        segundo plano. Ação (pausar, lixeira, alerta, loja): faz como o botão do PC. Tipo
        desconhecido fica para uma versão do PC que o entenda: a resposta pede para o celular
        guardar e tentar depois ("retry").

        Args:
            phone: Celular que pediu.
            item: O cadastro.

        Returns:
            A resposta para o celular.
        """
        kind = item.get("kind", "product")
        loop = asyncio.get_running_loop()
        if kind == "action":
            try:
                return await loop.run_in_executor(None, _act, item)
            except Exception:
                log.exception("Falha na ação que veio do %s", phone.name)
                return {"ok": False, "error": "O PC não conseguiu fazer isto."}
        if kind == "flight":
            try:
                answer = await loop.run_in_executor(None, _add_flight, item)
            except Exception:
                log.exception("Falha ao adicionar o voo que veio do %s", phone.name)
                return {"ok": False, "error": "O PC não conseguiu salvar este voo."}
            if answer["ok"] and not answer["already"]:
                threading.Thread(target=_check_flight, args=(answer["id"],), daemon=True).start()
            return answer
        if kind != "product" or not isinstance(item.get("url"), str):
            return {"ok": False, "error": UNKNOWN_REQUEST, "retry": True}
        title = item.get("title") if isinstance(item.get("title"), str) else None
        try:
            result = await loop.run_in_executor(None, _add_product, item["url"], title)
        except Exception:
            log.exception("Falha ao adicionar o produto que veio do %s", phone.name)
            result = adding.Added(ok=False, error="O PC não conseguiu salvar este produto.")
        if result.ok and not result.already:
            threading.Thread(
                target=discovery.run_reserved, args=(result.product_id,), daemon=True
            ).start()
        return result.message()

    async def _answer(self, phone: "Phone", sdp: str) -> None:
        """Responde a oferta WebRTC do celular e serve a lista pelo canal de dados.

        Args:
            phone: Celular que pediu a conexão.
            sdp: Oferta WebRTC do celular.
        """
        from aiortc import (
            RTCConfiguration,
            RTCIceServer,
            RTCPeerConnection,
            RTCSessionDescription,
        )

        servers = [RTCIceServer(url) for url in settings.mobile_stun_servers]
        peer = RTCPeerConnection(RTCConfiguration(servers))
        self.peers.add(peer)

        @peer.on("connectionstatechange")
        async def _state():
            """Esquece a conexão quando ela falha ou fecha."""
            if peer.connectionState in ("failed", "closed"):
                self.peers.discard(peer)
                await peer.close()

        @peer.on("datachannel")
        def _channel(channel):
            """Atende o canal de dados aberto pelo aparelho.

            Args:
                channel: Canal de dados WebRTC.
            """
            joiner = tunnel.Joiner()

            @channel.on("message")
            def _message(raw):
                """Atende páginas pedidas por outro PC, "get" com a lista e "ping" com "pong".

                Args:
                    raw: Mensagem recebida (JSON ou pedaço de página).
                """
                whole = joiner.add(raw)
                if whole is not None:
                    request_id, request = whole
                    if request.get("t") == "http":
                        asyncio.ensure_future(self._page(channel, phone, request_id, request))
                    return
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    return
                if msg.get("t") == "get":
                    with db.new_session() as session:
                        data = snapshot.build(session)
                    self._send_chunks(channel, {"t": "snapshot", "data": data})
                elif msg.get("t") == "ping":
                    channel.send(json.dumps({"t": "pong", "at": time.time()}))

        await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        await peer.setLocalDescription(await peer.createAnswer())  # já com os candidatos
        await self._send(phone, {"t": "answer", "sdp": peer.localDescription.sdp})

    async def _page(self, channel, phone: "Phone", request_id: int, request: dict) -> None:
        """Responde, pelo canal direto, a página pedida por outro PC.

        Args:
            channel: Canal de dados WebRTC.
            phone: Aparelho que pediu.
            request_id: Número do pedido, que volta na resposta.
            request: Pedido HTTP (ver app/mobile/tunnel.py).
        """
        try:
            reply = await self._fetch_page(phone, request)
        except Exception:
            log.exception("Falha na página pedida por %s", phone.name)
            reply = tunnel.response_payload(502, [], b"Falha no PC principal.")
        for frame in tunnel.frames("res", request_id, reply):
            channel.send(frame)

    async def _fetch_page(self, phone: "Phone", request: dict) -> dict:
        """Busca no servidor deste app a página pedida por outro PC.

        Só um PC pareado recebe a página, e nunca as que são só do principal. O cabeçalho
        `REMOTE_HEADER` leva o nome de quem pediu.

        Args:
            phone: Aparelho que pediu.
            request: Pedido HTTP (ver app/mobile/tunnel.py).

        Returns:
            A resposta pronta para voltar pelo canal; 401 se o aparelho foi removido e 403
            se ele não pode ver a página.
        """
        with db.new_session() as session:
            device = devices.by_pubkey(session, phone.pubkey)
            kind = device.kind if device is not None else None
        if kind is None:  # removido daqui: perde o acesso na hora
            return tunnel.response_payload(401, [], b"Este PC foi removido.")
        path = str(request.get("p") or "/")
        if kind != "pc" or not path.startswith("/") or path.startswith("//"):
            return tunnel.response_payload(403, [], "Não permitido.".encode())
        if path.split("?")[0].startswith(NOT_FOR_OTHER_PCS):
            return tunnel.response_payload(403, [], "Só no PC principal.".encode())
        headers = {k: v for k, v in (request.get("h") or {}).items() if k in tunnel.REQUEST_HEADERS}
        if urlsplit("//" + headers.get("host", "")).hostname not in LOCAL_HOSTS:
            headers.pop("host", None)
        headers[tunnel.REMOTE_HEADER] = quote(phone.name)
        transport = self.http_transport or httpx.AsyncHTTPTransport()
        async with httpx.AsyncClient(
            transport=transport,
            base_url=f"http://127.0.0.1:{settings.app_port}",
            timeout=PAGE_TIMEOUT,
            trust_env=False,
        ) as client:
            response = await client.request(
                str(request.get("m") or "GET"),
                path,
                headers=headers,
                content=tunnel.request_body(request),
            )
        return tunnel.response_payload(
            response.status_code, list(response.headers.multi_items()), response.content
        )

    @staticmethod
    def _send_chunks(channel, payload: dict) -> None:
        """Manda o conteúdo em pedaços, que o celular junta.

        O Safari aceita mensagens de até 64 KB.

        Args:
            channel: Canal de dados WebRTC.
            payload: Conteúdo a enviar.
        """
        text = json.dumps(payload, separators=(",", ":"))
        parts = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
        for index, part in enumerate(parts):
            channel.send(json.dumps({"t": "part", "i": index, "of": len(parts), "data": part}))


def _finish(loop: asyncio.AbstractEventLoop) -> None:
    """Espera as tarefas que sobraram (conexões com os relays, WebRTC) saírem antes de fechar."""
    pending = asyncio.all_tasks(loop)
    for task in pending:
        task.cancel()
    with contextlib.suppress(Exception):
        loop.run_until_complete(
            asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 5)
        )
    loop.close()


def _add_product(url: str, title: str | None) -> "adding.Added":
    """Adiciona o produto do link numa sessão própria (roda fora do loop).

    Args:
        url: Link enviado pelo celular.
        title: Nome digitado no celular, se houver.

    Returns:
        O resultado do cadastro.
    """
    with db.new_session() as session:
        return adding.add_from_link(session, url, title)


def _act(item: dict) -> dict:
    """Faz a ação do celular numa sessão própria (roda fora do loop).

    Args:
        item: A ação, como vem do celular.

    Returns:
        A resposta para o celular.
    """
    with db.new_session() as session:
        return actions.apply(session, item)


def _add_flight(item: dict) -> dict:
    """Cadastra o voo do celular numa sessão própria (roda fora do loop).

    Args:
        item: Campos do voo, como vêm do celular.

    Returns:
        A resposta para o celular.
    """
    with db.new_session() as session:
        return flights.add_from_phone(session, item)


def _check_flight(flight_id: int) -> None:
    """Faz a 1ª checagem do voo novo no Google Voos, como o formulário do PC faz.

    Args:
        flight_id: Voo recém-cadastrado.
    """
    with db.new_session() as session:
        flight = session.get(flights.Flight, flight_id)
        if flight is not None:
            try:
                flights.check(session, flight)
            except Exception:
                log.exception("Falha na 1ª checagem do voo %s", flight_id)


service = Sync()
