"""O alerta de preço baixo também vai para os celulares com notificação ligada."""

import json
import logging

from sqlmodel import Session

from app.mobile import devices, push

log = logging.getLogger(__name__)


def notify_phones(
    session: Session, title: str, body: str, product_id: int, url: str, send=push.send
) -> None:
    phones = [d for d in devices.paired(session) if d.push_subscription]
    if not phones:
        return
    vapid = devices.identity(session).vapid_private
    payload = {"title": title, "body": body, "product": product_id, "url": url}
    for phone in phones:
        result = send(json.loads(phone.push_subscription), payload, vapid)
        if result is push.Result.gone:
            log.info("%s desligou as notificações; parei de mandar", phone.name)
            devices.drop_push(session, phone.id)
