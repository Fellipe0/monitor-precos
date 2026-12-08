"""Telas Celular (instalar o app e conectar pelo QR code) e Aparelhos (ver e remover)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session

from app.config import settings
from app.db import get_session
from app.mobile import devices, selftest, sync
from app.models import MobileDevice
from app.web.routes import _redirect, templates

router = APIRouter()


def qr_svg(text: str) -> str:
    import segno

    return segno.make(text, error="l").svg_inline(scale=5, border=2, dark="#111", light="#fff")


templates.env.filters["qr"] = qr_svg


@router.get("/mobile")
def mobile_page(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(
        request,
        "mobile.html",
        {
            "app_url": settings.mobile_app_url,
            "phones": devices.phones(session),
        },
    )


@router.get("/devices")
def devices_page(request: Request, session: Session = Depends(get_session)):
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
    if devices.remove(session, device_id) is None:
        raise HTTPException(404, "Celular não encontrado")
    sync.service.refresh()
    return _redirect(request, "/devices?msg=device_removed")


@router.get("/mobile/selftest")
def mobile_selftest():
    return selftest.run()
