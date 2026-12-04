"""Aviso de preço baixo: notificação do Windows com o botão "Abrir loja".

No Mac e no Linux, notificação simples do sistema (sem o botão). Sem `osascript`/`notify-send`
(ex.: container de desenvolvimento) o alerta só vai para o log; o registro em `alerts` é feito
pelo monitor de qualquer jeito.
"""

import logging
import shutil
import subprocess
import sys
import threading
from decimal import Decimal

from app.money import brl

log = logging.getLogger(__name__)


def format_message(
    product_title: str, store_name: str, price: Decimal, reference_price: Decimal, pct_below
) -> tuple[str, str]:
    pct = f"{Decimal(str(pct_below)):.1f}".replace(".", ",")
    title = f"📉 {product_title}"
    body = f"{brl(price)} na {store_name} — {pct}% abaixo do valor médio ({brl(reference_price)})"
    return title, body


def notify(
    product_title: str,
    store_name: str,
    price: Decimal,
    reference_price: Decimal,
    pct_below,
    offer_url: str,
) -> None:
    title, body = format_message(product_title, store_name, price, reference_price, pct_below)
    log.info("ALERTA %s | %s | %s", title, body, offer_url)
    if sys.platform != "win32":
        show(title, body)
        return
    # toast() espera a notificação sumir; em thread própria não trava o job do agendador.
    threading.Thread(target=_show_toast, args=(title, body, offer_url), daemon=True).start()


def _show_toast(title: str, body: str, url: str) -> None:
    try:
        from win11toast import toast

        toast(
            title,
            body,
            on_click=url,
            button={"activationType": "protocol", "arguments": url, "content": "Abrir loja"},
        )
    except Exception:
        log.exception("Notificação do Windows falhou; o alerta ficou registrado no app")


def show(title: str, body: str) -> None:
    """Mac e Linux: notificação simples do sistema. Falhar não derruba quem chamou."""
    if sys.platform == "darwin":
        # Texto como argv, não dentro do script: o nome vem da loja e não pode virar AppleScript.
        script = "display notification (item 2 of argv) with title (item 1 of argv)"
        command = ["osascript", "-e", "on run argv", "-e", script, "-e", "end run", title, body]
    else:
        command = ["notify-send", "--app-name=Price Monitor", title, body]
    if not shutil.which(command[0]):
        return
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        log.exception("Notificação do sistema falhou")
