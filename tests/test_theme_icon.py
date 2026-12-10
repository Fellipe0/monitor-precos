"""O ícone da janela do PC segue o tema que a tela está usando."""

import sys

import pytest

from app import theme_icon


def test_dark_theme_uses_the_dark_icon() -> None:
    """Tema escuro escolhe o ícone preto com verde; claro, o azul."""
    assert theme_icon.icon_for(dark=True).name == "icon-dark.ico"
    assert theme_icon.icon_for(dark=False).name == "icon.ico"
    assert theme_icon.icon_for(dark=True).exists()
    assert theme_icon.icon_for(dark=False).exists()


def test_the_page_tells_the_window_which_icon_to_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tela avisa o tema e a janela troca o ícone (no Windows)."""
    applied = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(theme_icon, "_apply_on_windows", applied.append)
    theme_icon.WindowApi().theme(True)
    theme_icon.WindowApi().theme(False)
    assert [path.name for path in applied] == ["icon-dark.ico", "icon.ico"]


def test_outside_windows_the_window_keeps_its_icon(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Mac e no Linux o ícone da janela não é trocado."""
    applied = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(theme_icon, "_apply_on_windows", applied.append)
    theme_icon.WindowApi().theme(True)
    assert applied == []


def test_a_failure_changing_the_icon_does_not_break_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Se o Windows recusar a troca, só fica no log: a tela segue funcionando."""

    def broken(path: object) -> None:
        """Falha como uma chamada do Windows recusada.

        Args:
            path: O ícone (ignorado).

        Raises:
            OSError: Sempre.
        """
        raise OSError("recusado")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(theme_icon, "_apply_on_windows", broken)
    theme_icon.WindowApi().theme(True)
