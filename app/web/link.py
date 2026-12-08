"""Tela "Outro PC" e o repasse das páginas para o PC principal.

Ligado a um principal, este PC vira uma janela para ele: toda página vai pelo canal direto
(app/mobile/link.py) e volta como veio, com uma faixa dizendo de qual PC é. Ficam aqui só a
própria tela "Outro PC", os arquivos estáticos, /health e o aviso de atualização deste PC.
"""

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from app.mobile import link
from app.web.routes import templates

router = APIRouter()

LOCAL_PATHS = ("/client", "/static/", "/health", "/update")
MAIN_MARK = b'<main class="content">'


def _is_local(path: str) -> bool:
    """Diz se a página é deste PC, e não do principal.

    Args:
        path: Caminho pedido.

    Returns:
        True se o caminho está em `LOCAL_PATHS`.
    """
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in LOCAL_PATHS)


def _context(**extra) -> dict:
    """Contexto das telas de "Outro PC".

    Args:
        **extra: Campos a mais para o template.

    Returns:
        O contexto com a situação da ligação.
    """
    return {"link": link.service.status(), "link_page": True, **extra}


def _banner(request: Request) -> bytes:
    """Faixa que diz de qual PC é a página.

    Args:
        request: Requisição atual.

    Returns:
        O HTML da faixa.
    """
    html = templates.get_template("partials/link_banner.html").render(
        request=request, link=link.service.status()
    )
    return html.encode()


async def proxy_to_main_pc(request: Request, call_next):
    """Middleware que repassa para o PC principal as páginas que não são deste PC.

    Sem principal configurado, ou com página local, segue normalmente. Com o principal fora
    do ar, mostra a página de aviso.

    Args:
        request: Requisição atual.
        call_next: Próximo passo do FastAPI.

    Returns:
        A resposta do principal (com a faixa, se for página), a de aviso ou a deste PC.
    """
    if not link.service.active or _is_local(request.url.path):
        return await call_next(request)
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    try:
        reply = await link.service.fetch(
            request.method, path, dict(request.headers), await request.body()
        )
    except link.Unavailable as exc:
        if request.headers.get("hx-request"):  # botão: recarrega e mostra a página do aviso
            return Response(status_code=204, headers={"HX-Refresh": "true"})
        removed = isinstance(exc, link.Removed)
        return templates.TemplateResponse(
            request, "link_offline.html", _context(removed=removed), status_code=503
        )
    body = reply.body
    content_type = next((v for k, v in reply.headers if k.lower() == "content-type"), "")
    if content_type.startswith("text/html") and MAIN_MARK in body:
        body = body.replace(MAIN_MARK, MAIN_MARK + _banner(request), 1)
    response = Response(content=body, status_code=reply.status)
    for key, value in reply.headers:
        if key.lower() != "content-type":
            response.headers.append(key, value)
        else:
            response.headers[key] = value
    return response


@router.get("/client")
def client_page(request: Request):
    """Mostra a tela "Outro PC".

    Args:
        request: Requisição atual.

    Returns:
        A página.
    """
    return templates.TemplateResponse(request, "client.html", _context())


@router.get("/client/status")
def client_status(request: Request):
    """Mostra a situação da ligação com o principal (a tela consulta de tempos em tempos).

    Args:
        request: Requisição atual.

    Returns:
        O trecho da página com a situação.
    """
    return templates.TemplateResponse(request, "partials/link_status.html", _context())


@router.post("/client/connect")
def client_connect(request: Request, code: str = Form(""), name: str = Form("")):
    """Liga este PC ao principal pelo código de conexão.

    Args:
        request: Requisição atual.
        code: Código de conexão (ou link do QR code) copiado no principal.
        name: Nome deste PC; padrão: o nome do computador.

    Returns:
        O trecho da página com a situação, ou com o erro se o código não vale.
    """
    try:
        link.service.connect(code.strip(), name.strip() or link.computer_name())
    except link.InvalidCode:
        return templates.TemplateResponse(
            request,
            "partials/link_status.html",
            _context(error="Código inválido. Copie de novo em Aparelhos, no PC principal."),
        )
    return templates.TemplateResponse(request, "partials/link_status.html", _context())


@router.post("/client/disconnect")
def client_disconnect(request: Request):
    """Desliga este PC do principal; ele volta a mostrar os próprios dados.

    Args:
        request: Requisição atual.

    Returns:
        O redirecionamento para a tela "Outro PC".
    """
    link.service.disconnect()
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": "/client"})
    return RedirectResponse("/client", status_code=303)
