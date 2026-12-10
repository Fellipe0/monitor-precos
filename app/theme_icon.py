"""Ícone da janela que segue o tema claro ou escuro do Windows.

O exe e os atalhos têm um ícone fixo (o azul, guardado no arquivo). Com a janela aberta,
este módulo troca o ícone da barra de título, do Alt+Tab e da barra de tarefas pelo do
tema atual, e de novo sempre que a pessoa muda o tema do Windows. No Mac e no Linux a
janela fica com o ícone fixo.
"""

import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "web" / "static"
PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
WINDOW_TITLE = "Price Monitor"
CHECK_EVERY = 2.0  # segundos entre uma olhada e outra no tema


def icon_for(dark: bool) -> Path:
    """Ícone do tema.

    Args:
        dark: Se o tema é escuro.

    Returns:
        O .ico preto com verde (escuro) ou azul com branco (claro).
    """
    return STATIC / ("icon-dark.ico" if dark else "icon.ico")


def windows_dark() -> bool:
    """Lê no registro se os apps do Windows estão no tema escuro.

    Returns:
        True no tema escuro; False no claro ou se não der para ler.
    """
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
    except OSError:
        return False
    return value == 0


def follow(
    apply: Callable[[Path], None],
    is_dark: Callable[[], bool],
    alive: Callable[[], bool],
    interval: float = CHECK_EVERY,
) -> None:
    """Põe o ícone do tema e troca quando o tema muda, enquanto a janela existir.

    Args:
        apply: Põe um .ico na janela.
        is_dark: Diz se o tema agora é escuro.
        alive: Diz se a janela ainda está aberta.
        interval: Segundos entre uma olhada e outra.
    """
    current = None
    while alive():
        dark = is_dark()
        if dark != current:
            apply(icon_for(dark))
            current = dark
        time.sleep(interval)


def follow_window_theme(window: object) -> None:
    """Roda junto com a janela (webview.start chama numa thread à parte).

    Args:
        window: Janela do pywebview.
    """
    if sys.platform != "win32":
        return
    _follow_on_windows(window)  # pragma: no cover - só no Windows, com janela de verdade


def _follow_on_windows(window: object) -> None:  # pragma: no cover - API do Windows
    """Acha a janela pelo processo e título e segue o tema até ela fechar.

    Args:
        window: Janela do pywebview (espera ela aparecer).
    """
    import ctypes

    window.events.shown.wait(30)
    user32 = ctypes.windll.user32
    hwnd = _find_window(user32)
    if not hwnd:
        log.warning("Janela não encontrada para trocar o ícone com o tema")
        return
    try:
        follow(
            lambda path: _set_icon(user32, hwnd, path),
            windows_dark,
            lambda: bool(user32.IsWindow(hwnd)),
        )
    except Exception:
        log.exception("Falha ao trocar o ícone da janela com o tema")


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
