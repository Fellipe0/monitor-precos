"""O alerta de preço baixo também vai para os celulares com notificação ligada."""

import json
import logging

from sqlmodel import Session

from app.mobile import devices, push

log = logging.getLogger(__name__)


def notify_phones(
    session: Session,
    title: str,
    body: str,
    product_id: int | None,
    url: str,
    send=push.send,
    flight_id: int | None = None,
) -> None:
    """Manda o alerta de preço baixo para os celulares com notificação ligada.

    Celular que desligou as notificações (o serviço de push responde "gone") perde a
    inscrição e para de receber.

    Args:
        session: Sessão do banco.
        title: Título da notificação.
        body: Texto da notificação.
        product_id: Id do produto, para o celular abrir a página certa; None no voo.
        url: Link da oferta (botão "Abrir loja").
        send: Função que entrega o push; trocada nos testes.
        flight_id: Id do voo, para o celular abrir a página do voo; None no produto.
    """
    phones = [d for d in devices.paired(session) if d.push_subscription]
    if not phones:
        return
    vapid = devices.identity(session).vapid_private
    payload = {"title": title, "body": body, "product": product_id, "url": url}
    if flight_id is not None:
        payload["flight"] = flight_id
    for phone in phones:
        result = send(json.loads(phone.push_subscription), payload, vapid)
        if result is push.Result.gone:
            log.info("%s desligou as notificações; parei de mandar", phone.name)
            devices.drop_push(session, phone.id)
