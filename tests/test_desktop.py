"""O monitor vive dentro do app: sobe com a janela e para quando ela fecha."""

import socket
import sys
import types

import httpx
import pytest
from fastapi import FastAPI

from app import desktop
from app.config import settings


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_monitor_starts_and_stops(monkeypatch):
    port = free_port()
    monkeypatch.setattr(settings, "app_port", port)
    tiny = FastAPI()
    tiny.get("/health")(lambda: {"app": "price-monitor"})
    monkeypatch.setattr(desktop.server, "app", tiny)

    owned = desktop.start_monitor(timeout=10)
    assert owned is not None
    assert httpx.get(f"http://127.0.0.1:{port}/health").json() == {"app": "price-monitor"}
    desktop.stop_monitor(*owned)
    assert not owned[1].is_alive()


# O uvicorn encerra a própria thread com SystemExit quando a porta está ocupada.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_start_monitor_reports_port_in_use(monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        monkeypatch.setattr(settings, "app_port", busy.getsockname()[1])
        monkeypatch.setattr(desktop.server, "app", FastAPI())
        assert desktop.start_monitor(timeout=10) is None


class FakeMonitor:
    should_exit = False


def fake_webview(events):
    module = types.ModuleType("webview")
    module.settings = {}
    module.create_window = lambda *a, **k: events.append("janela")
    module.start = lambda **k: events.append("fechou")
    return module


def test_closing_window_stops_monitor(monkeypatch):
    events, monitor = [], FakeMonitor()
    thread = types.SimpleNamespace(join=lambda timeout: events.append("parou"))
    monkeypatch.setitem(sys.modules, "webview", fake_webview(events))
    monkeypatch.setattr(desktop, "first_instance", lambda: True)
    monkeypatch.setattr(desktop.server, "already_running", lambda: False)
    monkeypatch.setattr(desktop, "migrate", lambda: events.append("migrou"))
    monkeypatch.setattr(desktop, "start_monitor", lambda: (monitor, thread))
    desktop.main()
    assert events == ["migrou", "janela", "fechou", "parou"]
    assert monitor.should_exit


def test_second_window_does_not_start_another_monitor(monkeypatch):
    started = []
    monkeypatch.setattr(desktop, "first_instance", lambda: False)
    monkeypatch.setattr(desktop, "_message", lambda *a, **k: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: started.append(1))
    desktop.main()
    assert started == []


@pytest.fixture
def quiet_desktop(monkeypatch):
    messages = []
    monkeypatch.setattr(desktop, "setup_logging", lambda: None)
    monkeypatch.setattr(desktop, "first_instance", lambda: True)
    monkeypatch.setattr(desktop, "_message", lambda text, error=False: messages.append(text))
    return messages


def test_existing_server_only_opens_the_window(monkeypatch, quiet_desktop):
    events = []
    monkeypatch.setitem(sys.modules, "webview", fake_webview(events))
    monkeypatch.setattr(desktop.server, "already_running", lambda: True)
    monkeypatch.setattr(desktop, "migrate", lambda: pytest.fail("migrou"))
    monkeypatch.setattr(desktop, "start_monitor", lambda: pytest.fail("subiu monitor"))
    desktop.main()
    assert events == ["janela", "fechou"]


def test_database_failure_shows_message(monkeypatch, quiet_desktop):
    def broken():
        raise OSError("sem permissão")

    monkeypatch.setattr(desktop.server, "already_running", lambda: False)
    monkeypatch.setattr(desktop, "migrate", broken)
    desktop.main()
    assert "banco de dados" in quiet_desktop[0]


def test_monitor_that_does_not_start_shows_message(monkeypatch, quiet_desktop):
    monkeypatch.setattr(desktop.server, "already_running", lambda: False)
    monkeypatch.setattr(desktop, "migrate", lambda: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: None)
    desktop.main()
    assert "porta" in quiet_desktop[0]


def test_installed_app_downloads_browser_in_background(monkeypatch, quiet_desktop):
    started = []

    class FakeThread:
        def __init__(self, target, daemon):
            started.append(target)

        def start(self):
            pass

    monkeypatch.setitem(sys.modules, "webview", fake_webview([]))
    monkeypatch.setattr(desktop, "FROZEN", True)
    monkeypatch.setattr(desktop.threading, "Thread", FakeThread)
    monkeypatch.setattr(desktop.server, "already_running", lambda: False)
    monkeypatch.setattr(desktop, "migrate", lambda: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: None)
    desktop.main()  # monitor não subiu: nem tenta baixar
    assert started == []
    thread = types.SimpleNamespace(join=lambda timeout: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: (FakeMonitor(), thread))
    desktop.main()
    assert started == [desktop.fetcher.install_browser]


def test_message_outside_windows_is_a_notification(monkeypatch):
    shown = []
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setattr(desktop.notifier, "show", lambda *a: shown.append(a))
    desktop._message("oi")
    assert shown == [("Price Monitor", "oi")]


def test_first_instance_outside_windows():
    if sys.platform == "win32":
        pytest.skip("no Windows usa o mutex de verdade")
    assert desktop.first_instance()


def test_migrate_creates_database(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'novo.db'}"
    real_config = desktop.db.alembic_config

    def config():
        cfg = real_config()
        cfg.set_main_option("sqlalchemy.url", url)
        return cfg

    monkeypatch.setattr(desktop.db, "alembic_config", config)
    desktop.migrate()
    assert (tmp_path / "novo.db").exists()


def test_downloaded_update_installs_after_the_window_closes(monkeypatch, quiet_desktop):
    events = []
    thread = types.SimpleNamespace(join=lambda timeout: events.append("parou"))
    monkeypatch.setitem(sys.modules, "webview", fake_webview(events))
    monkeypatch.setattr(desktop.server, "already_running", lambda: False)
    monkeypatch.setattr(desktop, "migrate", lambda: None)
    monkeypatch.setattr(desktop, "start_monitor", lambda: (FakeMonitor(), thread))
    monkeypatch.setattr(desktop.updater, "cleanup", lambda: events.append("limpou"))
    monkeypatch.setattr(
        desktop.updater, "run_pending_installer", lambda: events.append("instalador")
    )
    desktop.main()
    # O instalador só roda com o monitor parado: o banco fica fechado e intacto.
    assert events == ["limpou", "janela", "fechou", "parou", "instalador"]


def test_update_closes_the_window(monkeypatch, quiet_desktop):
    destroyed = []
    window = types.SimpleNamespace(destroy=lambda: destroyed.append(True))
    module = fake_webview([])
    module.create_window = lambda *a, **k: window
    monkeypatch.setitem(sys.modules, "webview", module)
    monkeypatch.setattr(desktop.server, "already_running", lambda: True)
    monkeypatch.setattr(desktop.updater, "run_pending_installer", lambda: False)
    desktop.main()
    desktop.updater.state.quit_hook()
    assert destroyed == [True]
