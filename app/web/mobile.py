"""Tela Aparelhos: conectar celulares e outros PCs pelo QR code ou código, ver e remover."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlmodel import Session

from app.db import get_session
from app.mobile import devices, selftest, sync
from app.models import MobileDevice
from app.web.routes import _redirect, templates

router = APIRouter()


def qr_svg(text: str) -> str:
    """Filtro `qr` dos templates: gera o QR code do texto em SVG.

    Args:
        text: Texto ou link a codificar.

    Returns:
        O SVG para pôr direto no HTML, sem tamanho fixo (o CSS define a largura).
    """
    import segno

    return segno.make(text, error="l").svg_inline(
        scale=5, border=2, dark="#111", light="#fff", omitsize=True
    )


templates.env.filters["qr"] = qr_svg
templates.env.globals["device_label"] = devices.label
templates.env.globals["name_max"] = devices.NAME_MAX


@router.get("/mobile")
def mobile_page() -> RedirectResponse:
    """Endereço da antiga tela Celular: celular e outro PC agora se conectam em Aparelhos.

    Returns:
        Redirecionamento para a tela Aparelhos.
    """
    return RedirectResponse("/devices", status_code=303)


@router.get("/devices")
def devices_page(request: Request, session: Session = Depends(get_session)):
    """Tela Aparelhos: como conectar, os aparelhos conectados e o estado da sincronização.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        A página renderizada.
    """
    return templates.TemplateResponse(
        request,
        "devices.html",
        {
            "phones": devices.phones(session),
            "computers": devices.computers(session),
            "sync": sync.service.status(),
        },
    )


@router.post("/mobile/pair")
def start_pairing(request: Request, session: Session = Depends(get_session)):
    """Começa um pareamento e mostra o QR code de "Adicionar aparelho".

    Liga a sincronização, que passa a esperar o celular nos relays.

    Args:
        request: Requisição atual.
        session: Sessão do banco.

    Returns:
        O trecho da página com o QR code do pareamento.
    """
    device, url = devices.start_pairing(session)
    sync.service.start()
    sync.service.refresh()
    code = devices.connection_code(session, device)
    return templates.TemplateResponse(
        request,
        "partials/mobile_pairing.html",
        {"device": device, "url": url, "code": code, "state": "waiting"},
    )


@router.get("/mobile/pair/{device_id}")
def pairing_status(request: Request, device_id: int, session: Session = Depends(get_session)):
    """Situação do pareamento, consultada pela tela de tempos em tempos.

    Args:
        request: Requisição atual.
        device_id: Id do aparelho em pareamento.
        session: Sessão do banco.

    Returns:
        O trecho da página: pareado (e avisa a lista de aparelhos), vencido ou ainda
        esperando, com o QR code.
    """
    device = session.get(MobileDevice, device_id)
    if device is not None and device.pubkey:
        response = templates.TemplateResponse(
            request, "partials/mobile_pairing.html", {"device": device, "state": "done"}
        )
        response.headers["HX-Trigger"] = "mobile-devices-changed"
        return response
    if device is None or device not in devices.waiting(session):
        return templates.TemplateResponse(
            request, "partials/mobile_pairing.html", {"device": None, "state": "expired"}
        )
    return templates.TemplateResponse(
        request,
        "partials/mobile_pairing.html",
        {
            "device": device,
            "url": devices.pairing_url(session, device),
            "code": devices.connection_code(session, device),
            "state": "waiting",
        },
    )


@router.post("/mobile/devices/{device_id}/delete")
def remove_device(request: Request, device_id: int, session: Session = Depends(get_session)):
    """Remove um celular conectado.

    Args:
        request: Requisição atual.
        device_id: Id do aparelho.
        session: Sessão do banco.

    Returns:
        Redirecionamento para a tela Aparelhos.

    Raises:
        HTTPException: 404 se o celular não existe.
    """
    if devices.remove(session, device_id) is None:
        raise HTTPException(404, "Celular não encontrado")
    sync.service.refresh()
    return _redirect(request, "/devices?msg=device_removed")


def _device_card(request: Request, device: MobileDevice | None, editing: bool = False) -> Response:
    """Card de um aparelho, para trocar no lugar do que está na tela.

    Args:
        request: Requisição atual.
        device: Aparelho, ou None se não existe.
        editing: Mostra o formulário do apelido no lugar do título.

    Returns:
        O trecho da página com o card.

    Raises:
        HTTPException: 404 se o aparelho não existe.
    """
    if device is None or device.pubkey is None:
        raise HTTPException(404, "Aparelho não encontrado")
    return templates.TemplateResponse(
        request, "partials/device_card.html", {"device": device, "editing": editing}
    )


@router.get("/mobile/devices/{device_id}/card")
def device_card(request: Request, device_id: int, session: Session = Depends(get_session)):
    """Card do aparelho como está (o Cancelar do apelido).

    Args:
        request: Requisição atual.
        device_id: Id do aparelho.
        session: Sessão do banco.

    Returns:
        O trecho da página com o card.
    """
    return _device_card(request, session.get(MobileDevice, device_id))


@router.get("/mobile/devices/{device_id}/rename")
def rename_form(request: Request, device_id: int, session: Session = Depends(get_session)):
    """Card com o formulário do apelido.

    Args:
        request: Requisição atual.
        device_id: Id do aparelho.
        session: Sessão do banco.

    Returns:
        O trecho da página com o formulário.
    """
    return _device_card(request, session.get(MobileDevice, device_id), editing=True)


@router.post("/mobile/devices/{device_id}/rename")
def rename_device(
    request: Request,
    device_id: int,
    nickname: str = Form(""),
    session: Session = Depends(get_session),
):
    """Salva o apelido do aparelho (vazio volta ao nome que ele mandou).

    Args:
        request: Requisição atual.
        device_id: Id do aparelho.
        nickname: Apelido digitado.
        session: Sessão do banco.

    Returns:
        O card com o apelido novo.
    """
    return _device_card(request, devices.rename(session, device_id, nickname))


@router.get("/mobile/selftest")
def mobile_selftest():
    """Confere se o app tem tudo o que o celular usa (usado pelo instalador).

    Returns:
        O relatório de app.mobile.selftest.run().
    """
    return selftest.run()
