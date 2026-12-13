"""Testes dos pedidos que vieram do celular (cadastro feito com o PC desligado)."""

from datetime import timedelta

from sqlmodel import Session

from app.mobile import devices, requests
from app.models import MobileDevice, MobileRequest, utcnow


def _device(session: Session) -> MobileDevice:
    """Cria um celular pareado.

    Args:
        session: Sessão do banco.

    Returns:
        O aparelho.
    """
    device = MobileDevice(secret="s" * 43, pubkey="ab" * 32, paired_at=utcnow())
    session.add(device)
    session.commit()
    session.refresh(device)
    return device


def test_answer_of_a_request_is_kept_and_found_again(session: Session) -> None:
    """A resposta de um pedido fica guardada e é achada de novo pelo id."""
    device = _device(session)

    requests.record(session, device.id, "q1", {"ok": True, "id": 3, "title": "Cooktop"})

    assert requests.answer_of(session, device.id, "q1") == {"ok": True, "id": 3, "title": "Cooktop"}
    assert requests.answer_of(session, device.id, "q2") is None


def test_same_request_id_from_another_device_is_another_request(session: Session) -> None:
    """O mesmo id de pedido vindo de outro aparelho é outro pedido."""
    device = _device(session)

    requests.record(session, device.id, "q1", {"ok": True})

    assert requests.answer_of(session, device.id + 1, "q1") is None


def test_recent_answers_go_newest_first_and_limited(session: Session) -> None:
    """As respostas recentes vêm da mais nova para a mais velha, até o limite."""
    device = _device(session)
    for i in range(5):
        requests.record(session, device.id, f"q{i}", {"ok": True, "n": i})

    recent = requests.recent(session, device.id, limit=3)

    assert [r["req"] for r in recent] == ["q4", "q3", "q2"]
    assert recent[0] == {"req": "q4", "ok": True, "n": 4}


def test_answers_older_than_a_month_are_forgotten(session: Session) -> None:
    """Respostas com mais de um mês são apagadas."""
    device = _device(session)
    requests.record(session, device.id, "velho", {"ok": True})
    old = session.get(MobileRequest, 1)
    old.created_at = utcnow() - timedelta(days=40)
    session.add(old)
    session.commit()
    requests.record(session, device.id, "novo", {"ok": True})

    requests.purge(session)

    assert requests.answer_of(session, device.id, "velho") is None
    assert requests.answer_of(session, device.id, "novo") == {"ok": True}


def test_removing_the_device_forgets_its_requests(session: Session) -> None:
    """Remover o aparelho apaga os pedidos dele."""
    device = _device(session)
    requests.record(session, device.id, "q1", {"ok": True})

    devices.remove(session, device.id)

    assert requests.answer_of(session, device.id, "q1") is None


def test_try_later_answer_is_listed_but_the_request_is_done_again(session: Session) -> None:
    """Resposta "tente depois" vai para o celular, mas o pedido é atendido de novo."""
    device = _device(session)

    requests.record(session, device.id, "v1", {"ok": False, "retry": True})

    assert requests.answer_of(session, device.id, "v1") is None
    assert requests.recent(session, device.id) == [{"req": "v1", "ok": False, "retry": True}]
    requests.record(session, device.id, "v1", {"ok": True})
    assert requests.answer_of(session, device.id, "v1") == {"ok": True}
    requests.record(session, device.id, "v1", {"ok": False})  # definitiva não muda
    assert requests.answer_of(session, device.id, "v1") == {"ok": True}
