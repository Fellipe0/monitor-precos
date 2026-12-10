"""Ícone da janela do PC que segue o tema da tela (Sistema, Claro ou Escuro).

O exe e os atalhos têm um ícone fixo (o azul, guardado no arquivo). Com a janela aberta, a
tela (app/web/static/theme.js) avisa o tema em uso sempre que ele muda, e a janela troca o
ícone da barra de título, do Alt+Tab e da barra de tarefas. No Mac e no Linux a janela fica
com o ícone fixo.
"""

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "web" / "static"
WINDOW_TITLE = "Price Monitor"


def icon_for(dark: bool) -> Path:
    """Ícone do tema.

    Args:
        dark: Se o tema é escuro.

    Returns:
        O .ico preto com verde (escuro) ou azul com branco (claro).
    """
    return STATIC / ("icon-dark.ico" if dark else "icon.ico")


class WindowApi:
    """O que a tela pode pedir à janela (window.pywebview.api no JavaScript)."""

    def theme(self, dark: bool) -> None:
        """Troca o ícone da janela pelo do tema em uso.

        Args:
            dark: Se a tela está no tema escuro.
        """
        if sys.platform != "win32":
            return
        try:
            _apply_on_windows(icon_for(dark))
        except Exception:
            log.exception("Falha ao trocar o ícone da janela com o tema")


def _apply_on_windows(path: Path) -> None:  # pragma: no cover - API do Windows
    """Acha a janela do app e põe o ícone.

    Args:
        path: O .ico.
    """
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = _find_window(user32)
    if hwnd:
        _set_icon(user32, hwnd, path)
    else:
        log.warning("Janela não encontrada para trocar o ícone com o tema")


def _find_window(user32: object) -> int:  # pragma: no cover - API do Windows
    """Janela visível deste processo com o título do app.

    Args:
        user32: A user32.dll carregada pelo ctypes.

    Returns:
        O handle da janela, ou 0 se não achar.
    """
    import ctypes
    from ctypes import wintypes

    found = []
    pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def check(hwnd: int, _: int) -> bool:
        """Guarda a janela se for a do app.

        Args:
            hwnd: Janela da vez.
            _: Parâmetro extra (não usado).

        Returns:
            False para parar de procurar ao achar; True para continuar.
        """
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or not user32.IsWindowVisible(hwnd):
            return True
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        if title.value == WINDOW_TITLE:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(check, 0)
    return found[0] if found else 0


def _set_icon(user32: object, hwnd: int, path: Path) -> None:  # pragma: no cover - API do Windows
    """Troca os ícones pequeno (barra de título) e grande (Alt+Tab, barra de tarefas).

    Args:
        user32: A user32.dll carregada pelo ctypes.
        hwnd: Janela do app.
        path: O .ico.
    """
    import ctypes

    image_icon, load_from_file, wm_seticon = 1, 0x10, 0x80
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    for kind, metric in ((0, 49), (1, 11)):  # ICON_SMALL/SM_CXSMICON, ICON_BIG/SM_CXICON
        side = user32.GetSystemMetrics(metric)
        handle = user32.LoadImageW(None, str(path), image_icon, side, side, load_from_file)
        if handle:
            user32.SendMessageW(hwnd, wm_seticon, kind, handle)
    log.info("Ícone da janela trocado para %s", path.name)
