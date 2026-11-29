"""O monitor vive dentro do app: sobe com a janela e para quando ela fecha."""

import socket
import sys
import types

import httpx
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
