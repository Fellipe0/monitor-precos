"""Price Monitor, o app com janela própria e o monitor dentro dela.

A janela usa o WebView2 no Windows, o WebKit no Mac e o Qt no Linux.

O monitor (servidor + agendador) vive enquanto a janela estiver aberta e para quando ela fecha.
Ao abrir de novo, o agendador faz a verificação atrasada (ver app/scheduler.py).

    pythonw -m app.desktop   (é o que o atalho "Price Monitor" do menu Iniciar chama)

Nos instaladores (packaging/), o PyInstaller empacota este mesmo main().
"""

import logging
import sys
import threading
import time
from pathlib import Path

import uvicorn
from alembic import command

from app import db, theme_icon
from app import main as server
from app.config import FROZEN, settings, setup_logging
from app.services import notifier, updater
from app.sources import fetcher

log = logging.getLogger(__name__)

ICON = Path(__file__).parent / "web" / "static" / "icon.ico"
LOG_FILE = (settings.data_dir / "logs" / "app.log").resolve()
MUTEX_NAME = "Local\\PriceMonitorApp"
ERROR_ALREADY_EXISTS = 183

_mutex = []  # mantém o handle vivo enquanto o app roda


def first_instance() -> bool:
    """Garante uma janela só: abrir de novo não sobe um segundo monitor.

    No Windows usa um mutex nomeado; nos outros sistemas sempre deixa abrir (o servidor
    já recusa a porta em uso).

    Returns:
        True se esta é a primeira instância.
    """
    if sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _mutex.append(kernel32.CreateMutexW(None, False, MUTEX_NAME))
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def migrate() -> None:
    """Cria ou atualiza o banco ao abrir: o app não depende de rodar o Alembic à mão."""
    config = db.alembic_config()
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


def start_monitor(timeout: float = 30) -> tuple[uvicorn.Server, threading.Thread] | None:
    """Sobe servidor + agendador numa thread deste processo.

    Args:
        timeout: Segundos para esperar o servidor ficar pronto.

    Returns:
        (servidor, thread) se subiu, ou None se não subiu a tempo (ex.: porta em uso).
    """
    monitor = uvicorn.Server(
        uvicorn.Config(server.app, host=settings.app_host, port=settings.app_port, log_config=None)
    )
    thread = threading.Thread(target=monitor.run, name="monitor", daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    while not monitor.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.1)
    return (monitor, thread) if monitor.started else None


def stop_monitor(monitor: uvicorn.Server, thread: threading.Thread) -> None:
    """Para o servidor (o lifespan desliga o agendador) e espera a thread.

    Args:
        monitor: Servidor Uvicorn em execução.
        thread: Thread em que ele roda.
    """
    monitor.should_exit = True  # o lifespan desliga o agendador
    thread.join(timeout=15)
    log.info("Monitor parado junto com a janela")


def _message(text: str, error: bool = False) -> None:
    """Mostra um aviso para a pessoa.

    No Windows, uma caixa de mensagem; no Mac e no Linux, uma notificação do sistema.

    Args:
        text: Texto do aviso.
        error: Se é um erro (ícone de erro no Windows).
    """
    if sys.platform != "win32":  # Mac e Linux: o aviso vai como notificação do sistema
        notifier.show("Price Monitor", text)
        return
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, "Price Monitor", 0x10 if error else 0x40)


SERVER_FLAGS = ("--servidor", "--server")


def _console() -> None:  # pragma: no cover - só no Windows, com o app instalado
    """Abre um console para o modo servidor mostrar o código e o QR code.

    O app instalado no Windows não tem console; aberto de um terminal, usa o dele.
    """
    if sys.platform != "win32" or not FROZEN:
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    if not kernel32.AttachConsole(-1):  # aberto de um terminal: usa ele
        kernel32.AllocConsole()
    kernel32.SetConsoleOutputCP(65001)  # UTF-8: os blocos do QR code
    sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stderr = sys.stdout


def main() -> None:
    """Abre o app: prepara o banco, sobe o monitor e mostra a janela.

    Bloqueia até a janela fechar; aí para o monitor e roda o instalador da atualização,
    se houver um pendente.
    """
    if any(flag in SERVER_FLAGS for flag in sys.argv[1:]):
        _console()
        from app import server as server_mode  # `server` aqui é o app web (app.main)

        sys.exit(server_mode.main())
    setup_logging()
    if not first_instance():
        _message("O Price Monitor já está aberto.")
        return

    updater.cleanup()  # instalador da atualização anterior, se houver
    owned = None
    if server.already_running():  # servidor de fora (scripts\run.bat): a janela só mostra
        log.info("Servidor já no ar; abrindo só a janela")
    else:
        try:
            migrate()
        except Exception:
            log.exception("Falha ao preparar o banco")
            _message(f"Não foi possível preparar o banco de dados.\nVeja {LOG_FILE}", error=True)
            return
        owned = start_monitor()
        if owned is None:
            _message(
                f"Não foi possível iniciar o monitor (porta {settings.app_port} em uso?).\n"
                f"Veja {LOG_FILE}",
                error=True,
            )
            return
        if FROZEN:  # o instalador não traz o Chromium: baixa na 1ª vez, sem travar a janela
            threading.Thread(target=fetcher.install_browser, daemon=True).start()

    import webview

    webview.settings["ALLOW_FILE_URLS"] = False
    # Links "Abrir loja" (target=_blank) vão para o navegador padrão, onde a compra acontece.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window(
        "Price Monitor",
        f"http://127.0.0.1:{settings.app_port}/",
        width=1200,
        height=820,
        min_size=(420, 520),
        js_api=theme_icon.WindowApi(),  # a tela avisa o tema e a janela troca o ícone
    )
    # "Atualizar agora": fecha a janela para o instalador trocar os arquivos do programa.
    updater.set_quit_hook(lambda: window.destroy())
    try:
        # Linux: Qt, que vai dentro do instalador (o GTK/WebKit teria de bater com o do sistema).
        gui = "qt" if sys.platform.startswith("linux") else None
        # Fora do modo privado, a janela guarda o que a tela salva (a escolha de tema).
        webview.start(  # bloqueia até a janela fechar
            gui=gui,
            icon=str(ICON),
            private_mode=False,
            storage_path=str(settings.data_dir / "janela"),
        )
    finally:
        if owned:
            stop_monitor(*owned)
        # Monitor parado e banco fechado: o instalador da versão nova pode rodar.
        updater.run_pending_installer()


if __name__ == "__main__":
    main()
