"""Modo servidor: o Price Monitor sem janela, com os códigos de conexão no terminal.

Mostra o QR code (celular) e o código (outro PC) para conectar, e gera outro quando um é
usado ou vence.
"""

import io
import threading
from datetime import timedelta

import pytest
from mobile_relay import wait_for
from sqlmodel import SQLModel

from app import db, desktop, server
from app.mobile import crypto, devices, link, sync
from app.models import utcnow


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Banco em arquivo, como no app: serve_codes roda noutra thread (ver test_mobile_sync).

    Args:
        tmp_path: Pasta temporária do teste.
        monkeypatch: Fixture do pytest para trocar o engine do app.

    Yields:
        O engine do banco em arquivo.
    """
    file_engine = db.make_engine(f"sqlite:///{tmp_path / 'server.db'}")
    SQLModel.metadata.create_all(file_engine)
    monkeypatch.setattr(db, "engine", file_engine)
    yield file_engine
    file_engine.dispose()


def _hello(session, device, kind="pc", name="Notebook"):
    """Simula o aparelho lendo o código e mandando o "olá".

    Args:
        session: Sessão do banco.
        device: Aparelho do código.
        kind: "pc" ou "phone".
        name: Nome do aparelho.

    Returns:
        O aparelho pareado.
    """
    secret = devices.secret_of(device)
    content = crypto.encrypt(secret, {"t": "hello", "name": name, "kind": kind})
    tags = [["d", crypto.channel_tag(secret, "hello")]]
    event = crypto.sign_event(crypto.Keys(), devices.KIND_STORED, tags, content)
    return devices.accept_hello(session, event)


def test_pairing_screen_has_qr_code_link_and_code(session):
    """A tela de pareamento mostra o QR code, o link do celular e o código para outro PC."""
    out = io.StringIO()

    device = server.show_pairing(session, out)

    text = out.getvalue()
    assert device in devices.waiting(session)
    assert "▀" in text or "█" in text  # o QR code desenhado com blocos
    assert devices.pairing_url(session, device) in text
    code = devices.connection_code(session, device)
    assert code in text
    assert link.parse_code(code)["k"] == device.secret
    assert "15 minutos" in text


def test_new_code_after_one_is_used(session):
    """Código usado por um aparelho fica como pareado (e o servidor gera outro)."""
    out = io.StringIO()
    device = server.show_pairing(session, out)
    _hello(session, device, name="Notebook da sala")

    assert server.pairing_state(session, device.id) == "paired"


def test_new_code_after_one_expires(session):
    """Código vencido ou que sumiu fica como expirado (e o servidor gera outro)."""
    device = server.show_pairing(session, io.StringIO())
    device.expires_at = utcnow() - timedelta(seconds=1)
    session.add(device)
    session.commit()

    assert server.pairing_state(session, device.id) == "expired"
    assert server.pairing_state(session, 9999) == "expired"


def test_code_waits_while_nobody_used_it(session):
    """Código que ninguém usou continua esperando."""
    device = server.show_pairing(session, io.StringIO())

    assert server.pairing_state(session, device.id) == "waiting"


def test_serve_codes_keeps_one_code_ready_and_says_who_connected(engine, session, monkeypatch):
    """O servidor mantém um código pronto, diz quem conectou e mostra um novo."""
    refreshed = []
    monkeypatch.setattr(sync.service, "refresh", lambda: refreshed.append(1))
    out = io.StringIO()
    stop = threading.Event()
    worker = threading.Thread(target=server.serve_codes, args=(stop, out, 0.02))
    worker.start()
    try:
        wait_for(lambda: len(devices.waiting(session)) == 1)
        first = devices.waiting(session)[0]
        _hello(session, first, kind="pc", name="Notebook da sala")

        wait_for(lambda: "Notebook da sala conectado" in out.getvalue())
        wait_for(lambda: [d.id for d in devices.waiting(session)] not in ([], [first.id]))
    finally:
        stop.set()
        worker.join(5)

    assert not worker.is_alive()
    assert refreshed  # a sincronização passa a escutar o código novo


def test_main_runs_the_monitor_without_window_until_stopped(monkeypatch):
    """O modo servidor sobe o monitor sem janela e para tudo no Ctrl+C."""
    calls = []
    monkeypatch.setattr(desktop, "first_instance", lambda: True)
    monkeypatch.setattr(desktop, "migrate", lambda: calls.append("migrate"))
    monkeypatch.setattr(desktop, "start_monitor", lambda: ("monitor", "thread"))
    monkeypatch.setattr(desktop, "stop_monitor", lambda *a: calls.append(("stop", a)))
    monkeypatch.setattr(sync.service, "start", lambda: calls.append("sync"))
    monkeypatch.setattr(sync.service, "stop", lambda: calls.append("sync-stop"))

    def serve(stop, out, poll=2.0):
        """Simula o Ctrl+C enquanto os códigos estão na tela.

        Args:
            stop: Evento de parada (ignorado).
            out: Onde escrever (ignorado).
            poll: Segundos entre conferências (ignorado).

        Raises:
            KeyboardInterrupt: Sempre.
        """
        calls.append("codes")
        raise KeyboardInterrupt  # Ctrl+C no terminal

    monkeypatch.setattr(server, "serve_codes", serve)
    out = io.StringIO()

    assert server.main(out=out) == 0
    assert calls == ["migrate", "sync", "codes", "sync-stop", ("stop", ("monitor", "thread"))]
    assert "Ctrl+C" in out.getvalue()


def test_main_refuses_a_second_copy(monkeypatch):
    """Com o app já aberto, o modo servidor não começa e explica."""
    monkeypatch.setattr(desktop, "first_instance", lambda: False)
    out = io.StringIO()

    assert server.main(out=out) == 1
    assert "já está aberto" in out.getvalue()


def test_main_explains_when_the_port_is_busy(monkeypatch):
    """Com a porta ocupada, o modo servidor não começa e fala da porta."""
    monkeypatch.setattr(desktop, "first_instance", lambda: True)
    monkeypatch.setattr(desktop, "migrate", lambda: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: None)
    out = io.StringIO()

    assert server.main(out=out) == 1
    assert "porta" in out.getvalue()


def test_main_explains_when_the_database_fails(monkeypatch):
    """Com falha no banco, o modo servidor não começa e fala do banco de dados."""
    monkeypatch.setattr(desktop, "first_instance", lambda: True)

    def broken():
        """Simula a falha ao preparar o banco.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("disco cheio")

    monkeypatch.setattr(desktop, "migrate", broken)
    out = io.StringIO()

    assert server.main(out=out) == 1
    assert "banco de dados" in out.getvalue()


def test_server_mode_does_not_use_another_pc_as_main(monkeypatch, tmp_path):
    """Servidor é o principal: se este PC estava ligado a outro, avisa e não usa."""
    monkeypatch.setattr(link.service, "_config_file", tmp_path / "pc_principal.json")
    (tmp_path / "pc_principal.json").write_text("{}")
    monkeypatch.setattr(desktop, "first_instance", lambda: True)
    out = io.StringIO()

    assert server.main(out=out) == 1
    assert "Outro PC" in out.getvalue()


@pytest.mark.parametrize("argv", [["PriceMonitor.exe", "--servidor"], ["x", "--server"]])
def test_desktop_app_with_server_flag_runs_server_mode(monkeypatch, argv):
    """O app aberto com --servidor ou --server roda o modo servidor."""
    ran = []
    monkeypatch.setattr(server, "main", lambda **kw: ran.append(True) or 0)
    monkeypatch.setattr(desktop.sys, "argv", argv)
    monkeypatch.setattr(desktop, "_console", lambda: None)

    with pytest.raises(SystemExit) as stopped:
        desktop.main()

    assert ran == [True]
    assert stopped.value.code == 0
