"""O ícone da janela segue o tema claro ou escuro do Windows."""

import sys
import types

import pytest

from app import theme_icon


def fake_winreg(value: int | None) -> types.ModuleType:
    """Módulo winreg falso com o valor de AppsUseLightTheme.

    Args:
        value: 1 claro, 0 escuro, None se a chave não existir.

    Returns:
        O módulo falso.
    """
    module = types.ModuleType("winreg")
    module.HKEY_CURRENT_USER = "HKCU"

    class Key:
        """Chave aberta do registro (só serve de contexto).

        Args:
            path: Caminho da chave.
        """

        def __init__(self, path: str) -> None:
            """Guarda o caminho e falha se a chave não existir.

            Args:
                path: Caminho da chave.

            Raises:
                OSError: Se a chave não existir.
            """
            if value is None:
                raise OSError("chave não existe")
            self.path = path

        def __enter__(self) -> "Key":
            """Entra no contexto.

            Returns:
                A própria chave.
            """
            return self

        def __exit__(self, *exc: object) -> None:
            """Sai do contexto.

            Args:
                *exc: Exceção, se houver.
            """

    module.OpenKey = lambda root, path: Key(path)
    module.QueryValueEx = lambda key, name: (value, 4)
    return module


def test_dark_theme_uses_the_dark_icon() -> None:
    """Tema escuro escolhe o ícone preto com verde; claro, o azul."""
    assert theme_icon.icon_for(dark=True).name == "icon-dark.ico"
    assert theme_icon.icon_for(dark=False).name == "icon.ico"
    assert theme_icon.icon_for(dark=True).exists()
    assert theme_icon.icon_for(dark=False).exists()


def test_windows_dark_mode_is_read_from_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """AppsUseLightTheme 0 é tema escuro; 1 é claro; sem a chave, claro."""
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg(0))
    assert theme_icon.windows_dark() is True
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg(1))
    assert theme_icon.windows_dark() is False
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg(None))
    assert theme_icon.windows_dark() is False


def test_icon_changes_when_the_theme_changes() -> None:
    """Põe o ícone ao abrir e troca só quando o tema muda, até a janela fechar."""
    themes = iter([False, False, True, True, False])
    applied = []
    left = [5]

    def alive() -> bool:
        """Janela aberta enquanto houver tema para ler.

        Returns:
            Se a janela continua aberta.
        """
        left[0] -= 1
        return left[0] >= 0

    theme_icon.follow(applied.append, lambda: next(themes), alive, interval=0)
    assert [path.name for path in applied] == ["icon.ico", "icon-dark.ico", "icon.ico"]


def test_outside_windows_the_window_keeps_its_icon(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Mac e no Linux o ícone da janela não é trocado."""
    monkeypatch.setattr(sys, "platform", "linux")
    calls = []
    monkeypatch.setattr(theme_icon, "follow", lambda *a, **k: calls.append(a))
    theme_icon.follow_window_theme(object())
    assert calls == []
