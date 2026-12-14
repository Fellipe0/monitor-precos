"""Aviso de preço baixo em cada sistema, sem abrir notificação de verdade."""

import subprocess
import sys
import types
from decimal import Decimal

import pytest

from app.services import notifier

ARGS = ("Mouse", "Kabum", Decimal("90"), Decimal("100"), Decimal("10"), "https://loja/x")


def test_notify_outside_windows_uses_system_notification(monkeypatch):
    """Fora do Windows, o alerta vira notificação simples do sistema."""
    shown = []
    monkeypatch.setattr(notifier.sys, "platform", "linux")
    monkeypatch.setattr(notifier, "show", lambda title, body: shown.append((title, body)))
    notifier.notify(*ARGS)
    assert shown == [("📉 Mouse", "R$ 90,00 na Kabum — 10,0% abaixo do valor médio (R$ 100,00)")]


def test_notify_on_windows_opens_toast_in_background(monkeypatch):
    """No Windows, o toast abre numa thread própria, sem travar quem chamou."""
    started = []

    class FakeThread:
        """Thread falsa que só registra o que seria iniciado."""

        def __init__(self, target, args, daemon):
            """Registra a tarefa da thread.

            Args:
                target: Função da thread.
                args: Argumentos da função.
                daemon: Se a thread seria daemon.
            """
            started.append((target, args, daemon))

        def start(self):
            """Não inicia nada."""
            pass

    monkeypatch.setattr(notifier.sys, "platform", "win32")
    monkeypatch.setattr(notifier.threading, "Thread", FakeThread)
    notifier.notify(*ARGS)
    target, args, daemon = started[0]
    assert target is notifier._show_toast and daemon
    assert args[2] == "https://loja/x"


def test_toast_has_open_store_button(monkeypatch):
    """O toast do Windows tem o botão "Abrir loja" com o link da oferta."""
    calls = []
    fake = types.ModuleType("win11toast")
    fake.toast = lambda *a, **k: calls.append((a, k))
    monkeypatch.setitem(sys.modules, "win11toast", fake)
    notifier._show_toast("t", "b", "https://loja/x")
    ((args, kwargs),) = calls
    assert args == ("t", "b") and kwargs["on_click"] == "https://loja/x"
    assert kwargs["button"]["content"] == "Abrir loja"


def test_toast_failure_is_only_logged(monkeypatch, caplog):
    """Falha no toast do Windows só vai para o log."""
    fake = types.ModuleType("win11toast")
    fake.toast = lambda *a, **k: (_ for _ in ()).throw(OSError("sem WinRT"))
    monkeypatch.setitem(sys.modules, "win11toast", fake)
    notifier._show_toast("t", "b", "u")
    assert "Notificação do Windows falhou" in caplog.text


def test_linux_uses_notify_send(monkeypatch):
    """No Linux, a notificação usa o notify-send."""
    calls = []
    monkeypatch.setattr(notifier.sys, "platform", "linux")
    monkeypatch.setattr(notifier.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(notifier.subprocess, "run", lambda command, **k: calls.append(command))
    notifier.show("Título", "Corpo")
    assert calls == [["notify-send", "--app-name=Price Monitor", "Título", "Corpo"]]


def test_system_notification_failure_is_only_logged(monkeypatch, caplog):
    """Falha na notificação do sistema só vai para o log."""

    def fail(*a, **k):
        """Simula o notify-send travado.

        Args:
            *a: Ignorados.
            **k: Ignorados.

        Raises:
            subprocess.TimeoutExpired: Sempre.
        """
        raise subprocess.TimeoutExpired("notify-send", 10)

    monkeypatch.setattr(notifier.sys, "platform", "linux")
    monkeypatch.setattr(notifier.shutil, "which", lambda name: name)
    monkeypatch.setattr(notifier.subprocess, "run", fail)
    notifier.show("t", "b")
    assert "Notificação do sistema falhou" in caplog.text


def test_toast_button_text_can_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """O aviso de voo mostra o botão "Abrir no Google Voos"."""
    calls = []
    fake = types.ModuleType("win11toast")
    fake.toast = lambda *a, **k: calls.append((a, k))
    monkeypatch.setitem(sys.modules, "win11toast", fake)
    notifier._show_toast("t", "b", "https://www.google.com/travel/flights", "Abrir no Google Voos")
    assert calls[0][1]["button"]["content"] == "Abrir no Google Voos"


def test_flight_notice_on_windows_passes_its_button(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Windows, o texto do botão chega ao toast."""
    started = []

    class FakeThread:
        """Thread falsa que só registra o que seria iniciado."""

        def __init__(self, target, args, daemon):
            """Registra a tarefa da thread.

            Args:
                target: Função da thread.
                args: Argumentos da função.
                daemon: Se a thread seria daemon.
            """
            started.append(args)

        def start(self):
            """Não inicia nada."""

    monkeypatch.setattr(notifier.sys, "platform", "win32")
    monkeypatch.setattr(notifier.threading, "Thread", FakeThread)
    notifier.notify(*ARGS, button="Abrir no Google Voos")
    assert started[0][3] == "Abrir no Google Voos"
