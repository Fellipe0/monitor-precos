# /// script
# requires-python = ">=3.12"
# dependencies = ["aiortc>=1.9", "coincurve>=20", "websockets>=14", "pywebpush>=2", "segno>=1.6"]
# ///
"""Prova de conceito do app de celular: o lado do PC.

Mostra um QR code de pareamento, conversa com o celular pelos relays Nostr públicos, abre uma
conexão direta (WebRTC) para mandar a lista de produtos e deixa uma cópia cifrada na "caixa
postal" (evento Nostr guardado pelo relay) para quando a conexão direta não der. Também manda
uma notificação de teste (Web Push) quando o celular pede.

Descartável: serve para medir se o caminho funciona no iPhone e no Android, no 4G, antes de
construir o app de verdade. Nada aqui é importado por app/.

    uv run poc/mobile/pc.py [--db CAMINHO\\monitor.db] [--demo]

As dependências estão no cabeçalho acima (PEP 723): o uv instala sozinho, fora do projeto.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import segno
import websockets
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from coincurve import PrivateKey, PublicKeyXOnly
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from py_vapid import Vapid01
from pywebpush import WebPushException, webpush

log = logging.getLogger("poc")

# ---------------------------------------------------------------- Nostr e criptografia
# Cada mensagem é um evento Nostr assinado (Schnorr/secp256k1) com o conteúdo cifrado em
# AES-256-GCM pela chave do pareamento: os relays veem só chaves públicas aleatórias e bytes
# cifrados.

KIND_SIGNAL = 21059  # efêmero (20000-29999): o relay repassa e não guarda
KIND_MAILBOX = 30078  # endereçável (NIP-78): o relay guarda só o mais recente por "d"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Keys:
    def __init__(self, secret_hex: str | None = None):
        self.private = PrivateKey(bytes.fromhex(secret_hex)) if secret_hex else PrivateKey()
        self.public = PublicKeyXOnly.from_secret(self.private.secret).format().hex()

    @property
    def secret_hex(self) -> str:
        return self.private.secret.hex()


def event_id(pubkey: str, created_at: int, kind: int, tags: list, content: str) -> str:
    serial = json.dumps(
        [0, pubkey, created_at, kind, tags, content], separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(serial.encode()).hexdigest()


def sign_event(keys: Keys, kind: int, tags: list, content: str) -> dict:
    created_at = int(time.time())
    eid = event_id(keys.public, created_at, kind, tags, content)
    sig = keys.private.sign_schnorr(bytes.fromhex(eid), aux_randomness=os.urandom(32))
    return {
        "id": eid,
        "pubkey": keys.public,
        "created_at": created_at,
        "kind": kind,
        "tags": tags,
        "content": content,
        "sig": sig.hex(),
    }


def verify_event(event: dict) -> bool:
    expected = event_id(
        event["pubkey"], event["created_at"], event["kind"], event["tags"], event["content"]
    )
    if expected != event["id"]:
        return False
    key = PublicKeyXOnly(bytes.fromhex(event["pubkey"]))
    return key.verify(bytes.fromhex(event["sig"]), bytes.fromhex(event["id"]))


def encrypt(secret: bytes, payload: dict) -> str:
    nonce = os.urandom(12)
    data = AESGCM(secret).encrypt(nonce, json.dumps(payload).encode(), None)
    return b64url(nonce + data)


def decrypt(secret: bytes, content: str) -> dict:
    raw = unb64url(content)
    return json.loads(AESGCM(secret).decrypt(raw[:12], raw[12:], None))


def channel_tag(secret: bytes) -> str:
    """Valor do "d" da caixa postal: derivado da chave, não revela nada sobre ela."""
    return "pm-" + hashlib.sha256(b"price-monitor/mailbox" + secret).hexdigest()[:32]


DEFAULT_RELAYS = ["wss://relay.damus.io", "wss://nos.lol", "wss://relay.primal.net"]
DEFAULT_APP_URL = "https://fellipe0.github.io/monitor-precos/poc/"
STUN = "stun:stun.l.google.com:19302"
MAILBOX_EVERY = 5 * 60  # segundos: também é o "sinal de vida" do PC
VAPID_SUB = "https://github.com/Fellipe0/monitor-precos"


# ---------------------------------------------------------------- estado (chaves e aparelhos)


class State:
    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "state.json"
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.keys = Keys(data.get("pc_secret"))
        self.secret = unb64url(data["secret"]) if "secret" in data else os.urandom(32)
        self.devices: dict[str, dict] = data.get("devices", {})
        pem = folder / "vapid.pem"
        if not pem.exists():
            vapid = Vapid01()
            vapid.generate_keys()
            vapid.save_key(str(pem))
        self.vapid_pem = str(pem)
        self.vapid_public = b64url(
            Vapid01.from_file(self.vapid_pem).public_key.public_bytes(*_uncompressed_point_format())
        )
        self.save()

    def save(self) -> None:
        self.path.write_text(
            json.dumps(
                {
                    "pc_secret": self.keys.secret_hex,
                    "secret": b64url(self.secret),
                    "devices": self.devices,
                },
                indent=2,
            )
        )

    def pairing_url(self, app_url: str, relays: list[str]) -> str:
        blob = {"v": 1, "pc": self.keys.public, "k": b64url(self.secret), "r": relays}
        blob["vapid"] = self.vapid_public
        return app_url + "#p=" + b64url(json.dumps(blob, separators=(",", ":")).encode())


def _uncompressed_point_format():
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    return Encoding.X962, PublicFormat.UncompressedPoint


# ---------------------------------------------------------------- lista de produtos


def demo_snapshot() -> dict:
    now = time.time()
    return {
        "v": 1,
        "generated_at": now,
        "last_check_at": now - 3600,
        "products": [
            {
                "id": 1,
                "title": "Lava-louças 14 serviços (demonstração)",
                "status": "monitoring",
                "image": None,
                "best_price": "3299.00",
                "best_store": "Loja A",
                "best_url": "https://example.com/a",
                "reference_price": "3599.00",
            },
            {
                "id": 2,
                "title": "Cooktop de indução 4 bocas (demonstração)",
                "status": "monitoring",
                "image": None,
                "best_price": "1899.90",
                "best_store": "Loja B",
                "best_url": "https://example.com/b",
                "reference_price": "1850.00",
            },
        ],
    }


def db_snapshot(db_path: Path) -> dict:
    """Lê o banco do app sem tocar nele: copia banco + WAL para uma pasta temporária."""
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(db_path) + suffix)
            if src.exists():
                shutil.copy2(src, Path(tmp) / ("monitor.db" + suffix))
        con = sqlite3.connect(Path(tmp) / "monitor.db")
        con.row_factory = sqlite3.Row
        products = []
        for p in con.execute(
            "SELECT id, title, image_url, status, reference_price FROM products "
            "WHERE status != 'trashed' ORDER BY status = 'monitoring' DESC, title"
        ):
            best = con.execute(
                "SELECT o.last_price, o.url, s.name FROM offers o "
                "JOIN stores s ON s.id = o.store_id "
                "WHERE o.product_id = ? AND o.is_active AND s.enabled AND o.last_price IS NOT NULL "
                "AND o.match_status IN ('auto', 'confirmed') "
                "ORDER BY CAST(o.last_price AS REAL) LIMIT 1",
                (p["id"],),
            ).fetchone()
            products.append(
                {
                    "id": p["id"],
                    "title": p["title"],
                    "status": p["status"],
                    "image": p["image_url"],
                    "best_price": best["last_price"] if best else None,
                    "best_store": best["name"] if best else None,
                    "best_url": best["url"] if best else None,
                    "reference_price": p["reference_price"],
                }
            )
        last = con.execute("SELECT MAX(last_checked_at) FROM offers").fetchone()[0]
        con.close()
    return {
        "v": 1,
        "generated_at": time.time(),
        "last_check_at": _epoch(last),
        "products": products,
    }


def _epoch(text: str | None) -> float | None:
    """O banco guarda datas em UTC sem fuso ("2026-12-06 10:00:00")."""
    if not text:
        return None
    moment = datetime.fromisoformat(text)
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


# ---------------------------------------------------------------- relays Nostr


class Relays:
    def __init__(self, urls: list[str], on_event):
        self.urls = urls
        self.on_event = on_event
        self.sockets: dict[str, websockets.ClientConnection] = {}
        self.filters: list[dict] = []
        self.seen: set[str] = set()

    async def run(self) -> None:
        await asyncio.gather(*(self._keep(url) for url in self.urls))

    async def _keep(self, url: str) -> None:
        delay = 2
        while True:
            try:
                proxy = None if url.startswith("ws://127.") else True
                async with websockets.connect(url, open_timeout=10, proxy=proxy) as ws:
                    log.info("Relay conectado: %s", url)
                    self.sockets[url] = ws
                    delay = 2
                    for n, flt in enumerate(self.filters):
                        await ws.send(json.dumps(["REQ", f"s{n}", flt]))
                    async for raw in ws:
                        await self._handle(url, json.loads(raw))
            except Exception as exc:  # relay fora do ar: tenta de novo, sem derrubar os outros
                log.warning("Relay %s caiu (%s); nova tentativa em %ss", url, exc, delay)
            self.sockets.pop(url, None)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)

    async def _handle(self, url: str, msg: list) -> None:
        if msg[0] == "EVENT" and len(msg) == 3:
            event = msg[2]
            if event["id"] in self.seen or not verify_event(event):
                return
            self.seen.add(event["id"])
            await self.on_event(event)
        elif msg[0] == "OK" and not msg[2]:
            log.warning("Relay %s recusou o evento: %s", url, msg[3] if len(msg) > 3 else "")
        elif msg[0] == "NOTICE":
            log.info("Aviso do relay %s: %s", url, msg[1])

    async def publish(self, event: dict) -> int:
        sent = 0
        for ws in list(self.sockets.values()):
            try:
                await ws.send(json.dumps(["EVENT", event]))
                sent += 1
            except Exception:
                pass
        return sent


# ---------------------------------------------------------------- o PC


class Pc:
    def __init__(self, state: State, relays: list[str], snapshot):
        self.state = state
        self.snapshot = snapshot
        self.relays = Relays(relays, self.on_event)
        self.relays.filters = [
            {"kinds": [KIND_SIGNAL], "#p": [state.keys.public], "since": int(time.time()) - 60}
        ]
        self.peers: set[RTCPeerConnection] = set()

    async def send(self, to: str, payload: dict) -> None:
        content = encrypt(self.state.secret, payload)
        await self.relays.publish(sign_event(self.state.keys, KIND_SIGNAL, [["p", to]], content))

    async def publish_mailbox(self) -> None:
        content = encrypt(self.state.secret, {"t": "snapshot", "data": self.snapshot()})
        tags = [["d", channel_tag(self.state.secret)]]
        sent = await self.relays.publish(sign_event(self.state.keys, KIND_MAILBOX, tags, content))
        log.info("Caixa postal atualizada em %s relay(s)", sent)

    async def mailbox_loop(self) -> None:
        await asyncio.sleep(5)  # dá tempo de os relays conectarem
        while True:
            await self.publish_mailbox()
            await asyncio.sleep(MAILBOX_EVERY)

    async def on_event(self, event: dict) -> None:
        try:
            msg = decrypt(self.state.secret, event["content"])
        except Exception:
            return  # não é de um celular pareado
        sender = event["pubkey"]
        kind = msg.get("t")
        if kind == "hello":
            self.state.devices[sender] = {
                "name": msg.get("name", "Celular"),
                "push": msg.get("push"),
                "seen": time.time(),
            }
            self.state.save()
            log.info("Celular %s registrado (push: %s)", msg.get("name"), bool(msg.get("push")))
            await self.send(sender, {"t": "welcome"})
        elif kind == "offer":
            await self.answer(sender, msg["sdp"])
        elif kind == "push-test":
            asyncio.create_task(self.push_test(sender, msg.get("delay", 10)))

    async def answer(self, sender: str, sdp: str) -> None:
        log.info("Pedido de conexão direta de %s…", sender[:8])
        pc = RTCPeerConnection(RTCConfiguration([RTCIceServer(STUN)]))
        self.peers.add(pc)
        started = time.monotonic()

        @pc.on("connectionstatechange")
        async def _state():
            log.info("Conexão direta: %s", pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                self.peers.discard(pc)
                await pc.close()

        @pc.on("datachannel")
        def _channel(channel):
            @channel.on("open")
            def _open():
                pass

            @channel.on("message")
            def _message(raw):
                msg = json.loads(raw)
                if msg.get("t") == "get":
                    channel.send(json.dumps({"t": "snapshot", "data": self.snapshot()}))
                    log.info(
                        "Lista enviada pela conexão direta (%.1fs desde o pedido)",
                        time.monotonic() - started,
                    )
                    pair = _selected_pair(pc)
                    if pair:
                        log.info("Caminho: %s", pair)
                        channel.send(json.dumps({"t": "route", "info": pair}))
                elif msg.get("t") == "ping":
                    channel.send(json.dumps({"t": "pong", "at": msg.get("at")}))

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())  # aiortc junta os candidatos aqui
        await self.send(sender, {"t": "answer", "sdp": pc.localDescription.sdp})

    async def push_test(self, sender: str, delay: int) -> None:
        device = self.state.devices.get(sender)
        if not device or not device.get("push"):
            log.warning("Celular sem push registrado")
            return
        await asyncio.sleep(delay)
        products = self.snapshot()["products"]
        first = products[0] if products else {"title": "Teste", "best_price": None, "id": 0}
        body = {
            "title": "Preço abaixo do valor médio",
            "body": f"{first['title']}: R$ {first.get('best_price') or '—'}",
            "product": first["id"],
        }
        try:
            await asyncio.to_thread(
                webpush,
                subscription_info=device["push"],
                data=json.dumps(body),
                vapid_private_key=self.state.vapid_pem,
                vapid_claims={"sub": VAPID_SUB},
                ttl=3600,
            )
            log.info("Notificação de teste enviada")
        except WebPushException as exc:
            log.error("Falha no push: %s", exc)


def _selected_pair(pc: RTCPeerConnection) -> str | None:
    """Diz se o caminho escolhido foi direto (host/srflx) ou não, para o relatório do teste."""
    try:
        transport = pc.sctp.transport.transport
        pair = transport._connection._nominated  # aioice: par escolhido por componente
        local, remote = next(iter(pair.values())).local_candidate, None
        remote = next(iter(pair.values())).remote_candidate
        return f"local {local.type} {local.host} ↔ celular {remote.type} {remote.host}"
    except Exception:
        return None


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", type=Path, help="monitor.db do app (lido sem alterar)")
    parser.add_argument("--demo", action="store_true", help="usa produtos de demonstração")
    parser.add_argument("--relay", action="append", help="relay Nostr (repita para vários)")
    parser.add_argument("--app-url", default=DEFAULT_APP_URL)
    parser.add_argument("--state", type=Path, default=Path.home() / ".price-monitor-poc")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aioice").setLevel(logging.WARNING)

    if args.demo or not args.db:
        snapshot = demo_snapshot
    else:
        snapshot = lambda: db_snapshot(args.db)  # noqa: E731
        snapshot()  # falha cedo se o banco não abrir
    relays = args.relay or DEFAULT_RELAYS
    state = State(args.state)
    url = state.pairing_url(args.app_url, relays)
    print("\nAbra o app no celular e leia este QR code (ou cole o link):\n")
    if sys.stdout.isatty():
        segno.make(url, error="l").terminal(compact=True)
    qr_file = args.state / "pareamento.png"
    segno.make(url, error="l").save(qr_file, scale=6)
    print(f"\n{url}\n\nQR code também salvo em {qr_file}\n")
    if sys.platform == "win32":
        os.startfile(qr_file)  # abre a imagem: mais fácil de ler que o QR no terminal

    pc = Pc(state, relays, snapshot)
    await asyncio.gather(pc.relays.run(), pc.mailbox_loop())


if __name__ == "__main__":
    asyncio.run(main())
