"""Price Monitor como servidor: sem janela, para um PC que fica ligado e serve os outros.

Roda o mesmo monitor do app (servidor + agendador + sincronização) e mostra no terminal o
QR code para o celular e o código para outro PC. Usado um código ou vencido, mostra outro.
Os aparelhos conectados aparecem em Aparelhos de qualquer PC ligado a este.

    PriceMonitor.exe --servidor        (atalho "Price Monitor (servidor)" no menu Iniciar)
    uv run price-monitor-server        (do código-fonte)

Ctrl+C (ou fechar o terminal) para o servidor.
"""

import logging
import sys
import threading

from sqlmodel import Session

from app import db, desktop
from app.config import FROZEN, settings, setup_logging
from app.mobile import devices, link, sync
from app.models import MobileDevice
from app.sources import fetcher

log = logging.getLogger(__name__)


def _qr_text(text: str) -> str:
    """Desenha o QR code com caracteres, para o terminal.

    Args:
        text: Conteúdo do QR code.

    Returns:
        O QR code em texto.
    """
    import io

    import segno

    out = io.StringIO()
    segno.make(text, error="l").terminal(out=out, compact=True, border=2)
    return out.getvalue()


def show_pairing(session: Session, out) -> MobileDevice:
    """Cria um código novo e mostra os dois jeitos de usar: QR code (celular) e texto (PC).

    Args:
        session: Sessão do banco.
        out: Onde escrever (o terminal).

    Returns:
        O aparelho do código, esperando leitura.
    """
    device, url = devices.start_pairing(session)
    code = devices.connection_code(session, device)
    print(
        "\n"
        "Celular: no app do Price Monitor, toque em Ler QR code e aponte para este código.\n"
        f"{_qr_text(url)}"
        f"Ou abra no celular: {url}\n\n"
        "Outro PC: no Price Monitor dele, abra Outro PC no menu e cole este código:\n\n"
        f"    {code}\n\n"
        "O código vale por 15 minutos e serve para um aparelho só; depois aparece outro.\n",
        file=out,
        flush=True,
    )
    return device


def pairing_state(session: Session, device_id: int) -> str:
    """Diz em que pé está o código de conexão.

    Args:
        session: Sessão do banco.
        device_id: Aparelho do código.

    Returns:
        "paired" (alguém usou), "expired" (venceu ou sumiu) ou "waiting".
    """
    session.expire_all()
    device = session.get(MobileDevice, device_id)
    if device is not None and device.pubkey:
        return "paired"
    if device is None or device not in devices.waiting(session):
        return "expired"
    return "waiting"


def serve_codes(stop: threading.Event, out, poll: float = 2.0) -> None:
    """Mantém sempre um código pronto no terminal, até `stop`.

    Args:
        stop: Evento que encerra o laço.
        out: Onde escrever (o terminal).
        poll: Segundos entre uma conferência e outra.
    """
    while not stop.is_set():
        with db.new_session() as session:
            device_id = show_pairing(session, out).id
        sync.service.refresh()  # a sincronização passa a escutar o "olá" deste código
        while not stop.wait(poll):
            with db.new_session() as session:
                state = pairing_state(session, device_id)
                if state == "paired":
                    device = session.get(MobileDevice, device_id)
                    kind = "PC" if device.kind == "pc" else "celular"
                    print(f"{device.name} conectado ({kind}). Código novo:", file=out, flush=True)
            if state != "waiting":
                break


def _quiet_console() -> None:
    """No terminal ficam o código e os avisos; o detalhe continua em logs/app.log."""
    for handler in logging.getLogger().handlers:
        if type(handler) is logging.StreamHandler:
            handler.setLevel(logging.WARNING)


def main(out=None) -> int:
    """Roda o Price Monitor como servidor, sem janela, até Ctrl+C.

    Args:
        out: Onde escrever; padrão: o terminal.

    Returns:
        O código de saída: 0 se parou normalmente, 1 se não conseguiu começar.
    """
    out = out or sys.stdout
    setup_logging()
    _quiet_console()
    if not desktop.first_instance():
        print("O Price Monitor já está aberto neste PC. Feche o app antes.", file=out)
        return 1
    if link.service.active:
        print(
            "Este PC está usando outro como principal (Outro PC, no app). O servidor é o "
            "principal: desconecte lá antes de rodar como servidor.",
            file=out,
        )
        return 1
    try:
        desktop.migrate()
    except Exception:
        log.exception("Falha ao preparar o banco")
        print(f"Não foi possível preparar o banco de dados. Veja {desktop.LOG_FILE}", file=out)
        return 1
    owned = desktop.start_monitor()
    if owned is None:
        print(
            f"Não foi possível iniciar o monitor (porta {settings.app_port} em uso?). "
            f"Veja {desktop.LOG_FILE}",
            file=out,
        )
        return 1
    if FROZEN:  # o instalador não traz o Chromium: baixa na 1ª vez
        threading.Thread(target=fetcher.install_browser, daemon=True).start()
    sync.service.start()
    log.info("Modo servidor: monitor no ar, sem janela")
    print(
        "Price Monitor rodando como servidor (sem janela). Neste PC, a tela fica em "
        f"http://127.0.0.1:{settings.app_port}/ . Ctrl+C para parar.",
        file=out,
        flush=True,
    )
    stop = threading.Event()
    try:
        serve_codes(stop, out)
    except KeyboardInterrupt:
        print("\nParando o servidor…", file=out, flush=True)
    finally:
        stop.set()
        sync.service.stop()
        desktop.stop_monitor(*owned)
    return 0


def run() -> None:
    """Entrypoint `uv run price-monitor-server`."""
    sys.exit(main())
