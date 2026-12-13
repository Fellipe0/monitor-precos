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
    """Monta o título e o texto da notificação de preço baixo.

    Args:
        product_title: Nome do produto.
        store_name: Nome da loja.
        price: Preço da oferta.
        reference_price: Valor médio do produto.
        pct_below: Quanto o preço está abaixo do valor médio, em %.

    Returns:
        (título, texto) da notificação.
    """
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
    button: str = "Abrir loja",
) -> None:
    """Avisa de preço baixo com uma notificação do sistema.

    No Windows, o toast tem o botão "Abrir loja" e roda numa thread própria para não
    travar o agendador. No Mac e no Linux, é uma notificação simples.

    Args:
        product_title: Nome do produto.
        store_name: Nome da loja.
        price: Preço da oferta.
        reference_price: Valor médio do produto.
        pct_below: Quanto o preço está abaixo do valor médio, em %.
        offer_url: Link da oferta, aberto pelo botão.
        button: Texto do botão do Windows ("Abrir no Google Voos", nos voos).
    """
    title, body = format_message(product_title, store_name, price, reference_price, pct_below)
    log.info("ALERTA %s | %s | %s", title, body, offer_url)
    if sys.platform != "win32":
        show(title, body)
        return
    # toast() espera a notificação sumir; em thread própria não trava o job do agendador.
    threading.Thread(target=_show_toast, args=(title, body, offer_url, button), daemon=True).start()


def _show_toast(title: str, body: str, url: str, button: str = "Abrir loja") -> None:
    """Mostra o toast do Windows; falhar só vai para o log.

    Args:
        title: Título da notificação.
        body: Texto da notificação.
        url: Link aberto ao clicar ou pelo botão.
        button: Texto do botão.
    """
    try:
        from win11toast import toast

        toast(
            title,
            body,
            on_click=url,
            button={"activationType": "protocol", "arguments": url, "content": button},
        )
    except Exception:
        log.exception("Notificação do Windows falhou; o alerta ficou registrado no app")


def show(title: str, body: str) -> None:
    """Mostra uma notificação simples do sistema no Mac e no Linux.

    Sem `osascript`/`notify-send`, não faz nada. Falhar não derruba quem chamou.

    Args:
        title: Título da notificação.
        body: Texto da notificação.
    """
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
