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
    """Quebra a mensagem em pedaços que cabem no canal.

    Args:
        kind: Tipo da mensagem: "http" (pedido) ou "res" (resposta).
        request_id: Número do pedido.
        payload: Conteúdo da mensagem.

    Returns:
        Os pedaços em JSON, na ordem.
    """
    text = json.dumps({"t": kind, **payload}, separators=(",", ":"))
    parts = [text[i : i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    return [
        json.dumps({"t": "chunk", "id": request_id, "i": i, "of": len(parts), "data": part})
        for i, part in enumerate(parts)
    ]


class Joiner:
    """Junta os pedaços. `add` devolve (id, mensagem) quando a mensagem fica completa.

    Attributes:
        pending: Pedaços já recebidos, por número do pedido e posição.
    """

    def __init__(self):
        """Começa sem nenhum pedaço."""
        self.pending: dict[int, dict[int, str]] = {}

    def add(self, raw) -> tuple[int, dict] | None:
        """Guarda um pedaço recebido.

        Args:
            raw: Mensagem recebida pelo canal.

        Returns:
            (número do pedido, mensagem) quando chega o último pedaço; None enquanto falta
            algum, ou se a mensagem não é um pedaço válido.
        """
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
    """Codifica bytes em base64.

    Args:
        data: Bytes a codificar.

    Returns:
        O texto em base64.
    """
    return base64.b64encode(data).decode()


def request_payload(method: str, path: str, headers: dict, body: bytes) -> dict:
    """Monta o pedido HTTP que vai para o PC principal.

    Só passam os cabeçalhos de `REQUEST_HEADERS`.

    Args:
        method: Método HTTP.
        path: Caminho com a query string.
        headers: Cabeçalhos do pedido original.
        body: Corpo do pedido.

    Returns:
        O pedido pronto para `frames`.
    """
    kept = {k.lower(): v for k, v in headers.items() if k.lower() in REQUEST_HEADERS}
    return {"m": method.upper(), "p": path, "h": kept, "b": _b64(body)}


def request_body(payload: dict) -> bytes:
    """Corpo de um pedido recebido.

    Args:
        payload: Pedido montado por `request_payload`.

    Returns:
        O corpo decodificado.
    """
    return base64.b64decode(payload.get("b") or "")


def response_payload(status: int, headers: list[tuple[str, str]], body: bytes) -> dict:
    """Monta a resposta que volta para o outro PC.

    Os cabeçalhos de `DROP_RESPONSE_HEADERS` ficam de fora.

    Args:
        status: Código HTTP.
        headers: Cabeçalhos da resposta.
        body: Corpo da resposta.

    Returns:
        A resposta pronta para `frames`.
    """
    kept = [[k, v] for k, v in headers if k.lower() not in DROP_RESPONSE_HEADERS]
    return {"s": status, "h": kept, "b": _b64(body)}


@dataclass
class Reply:
    """Resposta do PC principal a um pedido.

    Attributes:
        status: Código HTTP.
        headers: Cabeçalhos, na ordem.
        body: Corpo.
    """

    status: int
    headers: list[tuple[str, str]]
    body: bytes

    @classmethod
    def from_payload(cls, payload: dict) -> "Reply":
        """Monta a resposta a partir do que chegou pelo canal.

        Args:
            payload: Resposta montada por `response_payload`.

        Returns:
            A resposta decodificada.
        """
        headers = [(str(k), str(v)) for k, v in payload.get("h", [])]
        return cls(int(payload["s"]), headers, base64.b64decode(payload.get("b") or ""))
