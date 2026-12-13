"""Pedidos que vieram do celular e as respostas que o PC deu.

O celular cadastra produtos (e, mais tarde, voos) mesmo com o PC desligado: guarda numa
fila e manda de novo até receber a resposta. O mesmo pedido pode chegar mais de uma vez
(pela fila nos relays e pelo envio direto, ou de novo depois que o PC reinicia); com a
resposta guardada aqui, ele é cadastrado uma vez só e a resposta é repetida.
"""

import json
from datetime import timedelta

from sqlmodel import Session, col, delete, select

from app.models import MobileRequest, utcnow

KEEP = timedelta(days=30)  # o celular busca a resposta bem antes disso
RECENT = 30  # respostas que vão na caixa postal "done" de cada celular


def _row(session: Session, device_id: int, req: str) -> MobileRequest | None:
    """Linha do pedido do aparelho.

    Args:
        session: Sessão do banco.
        device_id: Aparelho que pediu.
        req: Id do pedido.

    Returns:
        A linha, ou None.
    """
    return session.exec(
        select(MobileRequest).where(MobileRequest.device_id == device_id, MobileRequest.req == req)
    ).first()


def answer_of(session: Session, device_id: int, req: str) -> dict | None:
    """Resposta definitiva já dada a um pedido do aparelho.

    Resposta "tente depois" (retry: o PC ainda não sabe fazer esse cadastro) não conta: o
    pedido é atendido de novo quando chegar.

    Args:
        session: Sessão do banco.
        device_id: Aparelho que pediu.
        req: Id do pedido.

    Returns:
        A resposta, ou None se o pedido ainda tem que ser atendido.
    """
    row = _row(session, device_id, req)
    answer = json.loads(row.answer) if row else None
    return None if answer is None or answer.get("retry") else answer


def record(session: Session, device_id: int, req: str, answer: dict) -> None:
    """Guarda a resposta dada a um pedido do aparelho (troca uma "tente depois").

    Args:
        session: Sessão do banco.
        device_id: Aparelho que pediu.
        req: Id do pedido.
        answer: Resposta enviada ao celular.
    """
    row = _row(session, device_id, req) or MobileRequest(device_id=device_id, req=req, answer="")
    if row.answer and not json.loads(row.answer).get("retry"):
        return  # resposta definitiva não muda
    row.answer = json.dumps(answer)
    session.add(row)
    session.commit()


def recent(session: Session, device_id: int, limit: int = RECENT) -> list[dict]:
    """Últimas respostas dadas ao aparelho, da mais nova para a mais velha.

    Args:
        session: Sessão do banco.
        device_id: Aparelho.
        limit: Quantas no máximo.

    Returns:
        Cada resposta com o id do pedido em "req".
    """
    rows = session.exec(
        select(MobileRequest)
        .where(MobileRequest.device_id == device_id)
        .order_by(col(MobileRequest.id).desc())
        .limit(limit)
    ).all()
    return [{"req": r.req, **json.loads(r.answer)} for r in rows]


def purge(session: Session) -> None:
    """Apaga as respostas com mais de um mês.

    Args:
        session: Sessão do banco.
    """
    session.exec(delete(MobileRequest).where(col(MobileRequest.created_at) < utcnow() - KEEP))
    session.commit()


def forget_device(session: Session, device_id: int) -> None:
    """Apaga os pedidos de um aparelho removido (sem gravar: quem chama faz o commit).

    Args:
        session: Sessão do banco.
        device_id: Aparelho.
    """
    session.exec(delete(MobileRequest).where(col(MobileRequest.device_id) == device_id))
