"""Páginas do PC principal pelo canal direto (WebRTC) com outro PC.

O outro PC manda o pedido HTTP ("http") e o principal devolve a resposta ("res"). Cada lado
quebra a mensagem em pedaços ("chunk", no máximo `CHUNK` caracteres de dados), porque o canal
tem limite de tamanho por mensagem, e o `Joiner` junta de novo pelo número do pedido.
"""

import base64
import json
from dataclasses import dataclass

CHUNK = 16_000
REMOTE_HEADER = "x-price-monitor-remote"  # posto pelo principal: o nome do PC que pediu

# Cabeçalhos que passam de um lado para o outro. O resto (Origin, Cookie...) fica, para o
# principal tratar o pedido como vindo da própria janela. O Host (127.0.0.1 com a porta do outro
# PC) vai para os links que o principal monta apontarem para a janela de quem pediu.
REQUEST_HEADERS = {"host", "accept", "content-type", "hx-request", "hx-target", "hx-trigger",
                   "hx-trigger-name", "hx-current-url", "hx-boosted", "hx-prompt"}  # fmt: skip
DROP_RESPONSE_HEADERS = {"content-length", "transfer-encoding", "connection", "content-encoding",
                         "set-cookie", "date", "server"}  # fmt: skip


def frames(kind: str, request_id: int, payload: dict) -> list[str]:
    text = json.dumps({"t": kind, **payload}, separators=(",", ":"))
    parts = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    return [
        json.dumps({"t": "chunk", "id": request_id, "i": i, "of": len(parts), "data": part})
        for i, part in enumerate(parts)
    ]


class Joiner:
    """Junta os pedaços. `add` devolve (id, mensagem) quando a mensagem fica completa."""

    def __init__(self):
        self.pending: dict[int, dict[int, str]] = {}

    def add(self, raw) -> tuple[int, dict] | None:
        try:
            msg = json.loads(raw)
            if msg.get("t") != "chunk":
                return None
            request_id, index, total = int(msg["id"]), int(msg["i"]), int(msg["of"])
            data = str(msg["data"])
        except (TypeError, ValueError, KeyError, AttributeError):
            return None
        if not 0 <= index < total or total > 10_000:
            return None
        parts = self.pending.setdefault(request_id, {})
        parts[index] = data
        if len(parts) < total:
            return None
        del self.pending[request_id]
        try:
            return request_id, json.loads("".join(parts[i] for i in range(total)))
        except (KeyError, ValueError):
            return None


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def request_payload(method: str, path: str, headers: dict, body: bytes) -> dict:
    kept = {k.lower(): v for k, v in headers.items() if k.lower() in REQUEST_HEADERS}
    return {"m": method.upper(), "p": path, "h": kept, "b": _b64(body)}


def request_body(payload: dict) -> bytes:
    return base64.b64decode(payload.get("b") or "")


def response_payload(status: int, headers: list[tuple[str, str]], body: bytes) -> dict:
    kept = [[k, v] for k, v in headers if k.lower() not in DROP_RESPONSE_HEADERS]
    return {"s": status, "h": kept, "b": _b64(body)}


@dataclass
class Reply:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    @classmethod
    def from_payload(cls, payload: dict) -> "Reply":
        headers = [(str(k), str(v)) for k, v in payload.get("h", [])]
        return cls(int(payload["s"]), headers, base64.b64decode(payload.get("b") or ""))
