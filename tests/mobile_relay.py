"""Relay Nostr de mentira, em 127.0.0.1, para testar o app de celular sem internet.

Faz o que os relays públicos fazem com os eventos que o app usa: repassa os efêmeros (20000 a
29999), guarda só o mais recente de cada evento endereçável (30000 a 39999, por kind + autor +
"d") e responde REQ com os filtros kinds, authors, #p, #d e since.

Também é um "celular" de mentira: `Phone` fala com o relay como o app do celular fala.
"""

import asyncio
import json
import threading
import time

import websockets

from app.mobile import crypto, devices


def matches(flt: dict, event: dict) -> bool:
    """Diz se o evento passa no filtro de uma assinatura (REQ).

    Args:
        flt: Filtro com kinds, authors, since e etiquetas (#p, #d...).
        event: Evento Nostr.

    Returns:
        True se o evento atende a todas as condições do filtro.
    """
    if "kinds" in flt and event["kind"] not in flt["kinds"]:
        return False
    if "authors" in flt and event["pubkey"] not in flt["authors"]:
        return False
    if "since" in flt and event["created_at"] < flt["since"]:
        return False
    for key, values in flt.items():
        if key.startswith("#"):
            name = key[1:]
            if not any(t[0] == name and t[1] in values for t in event["tags"] if len(t) > 1):
                return False
    return True


class FakeRelay:
    """Relay Nostr em 127.0.0.1, numa thread com loop asyncio próprio.

    Attributes:
        stored: Eventos endereçáveis guardados, por (kind, autor, "d").
        received: Todos os eventos recebidos, em ordem.
        subs: Assinaturas abertas, por conexão.
        loop: Loop asyncio do relay.
        ready: Avisa quando o relay está ouvindo.
        thread: Thread do relay.
    """

    def __init__(self):
        """Sobe o relay numa porta livre e espera ele ficar pronto."""
        self.stored: dict[tuple, dict] = {}
        self.received: list[dict] = []
        self.subs: dict = {}
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(5)

    @property
    def url(self) -> str:
        """Endereço ws:// do relay."""
        return f"ws://127.0.0.1:{self.port}"

    def _run(self):
        """Corpo da thread: sobe o servidor e mantém o loop rodando."""
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._serve())
        self.loop.run_forever()

    async def _serve(self):
        """Abre o servidor websocket numa porta livre e avisa que está pronto."""
        self.server = await websockets.serve(self._handler, "127.0.0.1", 0, close_timeout=0.2)
        self.port = self.server.sockets[0].getsockname()[1]
        self.ready.set()

    async def _handler(self, ws):
        """Atende uma conexão: EVENT publica, REQ assina e manda os guardados, CLOSE encerra.

        Args:
            ws: Conexão websocket.
        """
        self.subs[ws] = {}
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg[0] == "EVENT":
                    await self._event(ws, msg[1])
                elif msg[0] == "REQ":
                    self.subs[ws][msg[1]] = msg[2:]  # vários filtros: vale qualquer um
                    for event in list(self.stored.values()):
                        if any(matches(f, event) for f in msg[2:]):
                            await ws.send(json.dumps(["EVENT", msg[1], event]))
                    await ws.send(json.dumps(["EOSE", msg[1]]))
                elif msg[0] == "CLOSE":
                    self.subs[ws].pop(msg[1], None)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.subs.pop(ws, None)

    async def _event(self, ws, event):
        """Recebe um evento: guarda se for endereçável, confirma e repassa aos assinantes.

        Args:
            ws: Conexão de quem publicou.
            event: Evento Nostr.
        """
        self.received.append(event)
        if 30000 <= event["kind"] < 40000:
            d = next((t[1] for t in event["tags"] if t[0] == "d"), "")
            self.stored[(event["kind"], event["pubkey"], d)] = event
        await ws.send(json.dumps(["OK", event["id"], True, ""]))
        for other, subs in list(self.subs.items()):
            for sub_id, filters in list(subs.items()):
                if any(matches(f, event) for f in filters):
                    try:
                        await other.send(json.dumps(["EVENT", sub_id, event]))
                    except websockets.ConnectionClosed:
                        pass

    def stored_with_tag(self, tag: str) -> list[dict]:
        """Eventos guardados com a etiqueta "d" dada.

        Args:
            tag: Valor da etiqueta "d".

        Returns:
            Os eventos.
        """
        return [e for (_, _, d), e in self.stored.items() if d == tag]

    def close(self):
        """Fecha o servidor e as conexões e para a thread."""

        async def _close():
            """Fecha o servidor sem esperar o aperto de mão de quem já foi embora."""
            self.server.close()
            for ws in list(self.subs):
                ws.transport.abort()  # sem esperar o aperto de mão de quem já foi embora
            await asyncio.wait_for(self.server.wait_closed(), 3)

        asyncio.run_coroutine_threadsafe(_close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


def wait_for(condition, timeout: float = 30.0, step: float = 0.05):
    """Espera a condição ficar verdadeira.

    Args:
        condition: Função sem argumentos, chamada até devolver algo verdadeiro.
        timeout: Segundos até desistir.
        step: Segundos entre as tentativas.

    Returns:
        O primeiro valor verdadeiro devolvido pela condição.

    Raises:
        AssertionError: A condição não aconteceu a tempo.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(step)
    raise AssertionError("condição não aconteceu a tempo")


class Phone:
    """O app do celular, do jeito que ele conversa com o PC.

    Attributes:
        relay: Relay usado.
        data: Dados lidos do QR code do pareamento.
        secret: Chave do aparelho.
        keys: Chaves Nostr do celular.
    """

    def __init__(self, relay: FakeRelay, pairing_url: str):
        """Lê o QR code do pareamento e cria as chaves do celular.

        Args:
            relay: Relay usado.
            pairing_url: Link do QR code de "Adicionar aparelho".
        """
        self.relay = relay
        self.data = json.loads(crypto.unb64url(pairing_url.split("#p=")[1]))
        self.secret = crypto.unb64url(self.data["k"])
        self.keys = crypto.Keys()

    def publish(self, event: dict) -> None:
        """Publica um evento no relay e espera a confirmação.

        Args:
            event: Evento Nostr assinado.
        """

        async def _send():
            """Conecta ao relay, envia o evento e lê a resposta."""
            async with websockets.connect(self.relay.url, proxy=None) as ws:
                await ws.send(json.dumps(["EVENT", event]))
                await ws.recv()

        asyncio.run(_send())

    def hello(self, name: str = "iPhone", push: dict | None = None) -> None:
        """Publica o "olá" do celular, que termina o pareamento.

        Args:
            name: Nome do celular.
            push: Assinatura de notificação, se houver.
        """
        content = crypto.encrypt(self.secret, {"t": "hello", "name": name, "push": push})
        tags = [["d", crypto.channel_tag(self.secret, "hello")]]
        self.publish(crypto.sign_event(self.keys, devices.KIND_STORED, tags, content))

    def queue(self, items: list[dict], keys: "crypto.Keys | None" = None) -> None:
        """Publica a fila do celular: o que foi cadastrado esperando o PC.

        Args:
            items: Itens da fila, cada um com "req" e "kind".
            keys: Chaves que assinam; por padrão, as do celular.
        """
        content = crypto.encrypt(self.secret, {"t": "queue", "items": items})
        tags = [["d", crypto.channel_tag(self.secret, "queue")]]
        self.publish(crypto.sign_event(keys or self.keys, devices.KIND_STORED, tags, content))

    def signal(self, payload: dict) -> None:
        """Manda uma mensagem efêmera, cifrada, para o PC.

        Args:
            payload: Conteúdo da mensagem.
        """
        content = crypto.encrypt(self.secret, payload)
        tags = [["p", self.data["pc"]]]
        self.publish(crypto.sign_event(self.keys, devices.KIND_SIGNAL, tags, content))

    def mailbox(self, purpose: str) -> dict | None:
        """Último evento guardado para este celular, já aberto.

        Args:
            purpose: Caixa a ler ("snapshot", "beat" ou "done").

        Returns:
            O conteúdo decifrado, ou None se o PC ainda não publicou.
        """
        events = self.relay.stored_with_tag(crypto.channel_tag(self.secret, purpose))
        events = [e for e in events if e["pubkey"] == self.data["pc"] and crypto.verify_event(e)]
        if not events:
            return None
        return crypto.decrypt(self.secret, events[-1]["content"])

    def answers(self) -> list[dict]:
        """Mensagens efêmeras que o PC mandou para este celular, já abertas.

        Returns:
            Os conteúdos decifrados, em ordem.
        """
        found = []
        for event in self.relay.received:
            if event["kind"] != devices.KIND_SIGNAL or event["pubkey"] != self.data["pc"]:
                continue
            if ["p", self.keys.public] not in event["tags"]:
                continue
            found.append(crypto.decrypt(self.secret, event["content"]))
        return found
