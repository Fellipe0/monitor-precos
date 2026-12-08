"""App FastAPI: ciclo de vida (banco, lojas, agendador), erros, /health e o entrypoint."""

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import __version__, db, scheduler
from app.config import LOCAL_HOSTS, settings, setup_logging
from app.mobile import devices as mobile_devices
from app.mobile import link as pc_link
from app.mobile import sync as mobile_sync
from app.sources import serpapi_shopping
from app.web import link as link_web
from app.web import mobile as mobile_web
from app.web.routes import router, templates

log = logging.getLogger(__name__)

WEB = Path(__file__).parent / "web"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _sync_serpapi_usage() -> None:
    with db.new_session() as session:
        serpapi_shopping.sync_usage(session)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging()
    if not db.is_migrated():
        message = "Banco de dados não está migrado. Rode: uv run alembic upgrade head"
        log.error(message)
        raise RuntimeError(message)
    with db.new_session() as session:
        db.seed_stores(session)
    scheduler.start()
    # Contador da SerpApi com o uso real já ao abrir (em segundo plano: sem rede não atrasa).
    threading.Thread(target=_sync_serpapi_usage, daemon=True).start()
    # Celular: só liga a sincronização se já tem celular pareado (ou quando pedirem um QR code).
    with db.new_session() as session:
        has_phones = bool(mobile_devices.paired(session))
    if has_phones:
        mobile_sync.service.start()
    # Este PC usa outro como principal: reabre a ligação com ele.
    if pc_link.service.active:
        pc_link.service.start()
    yield
    pc_link.service.stop()
    mobile_sync.service.stop()
    scheduler.shutdown()


app = FastAPI(title="Price Monitor", version=__version__, lifespan=lifespan)
# Ligado a um PC principal, as páginas vêm dele. Por dentro dos filtros abaixo: o pedido passa
# pelas mesmas checagens de host e origem antes de ir para o principal.
app.middleware("http")(link_web.proxy_to_main_pc)
# Host diferente de 127.0.0.1/localhost = DNS rebinding de algum site: recusa.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOCAL_HOSTS))
app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")
app.include_router(router)
app.include_router(mobile_web.router)
app.include_router(link_web.router)


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """Sem login, qualquer site aberto no navegador poderia mandar formulários para cá."""
    if request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
            return PlainTextResponse("Origem não permitida.", status_code=403)
    return await call_next(request)


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith(("/health", "/debug", "/api")) or (
        "application/json" in request.headers.get("accept", "")
    )


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if _wants_json(request):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    message = "Página não encontrada." if exc.status_code == 404 else str(exc.detail)
    return templates.TemplateResponse(
        request, "error.html", {"message": message, "code": exc.status_code},
        status_code=exc.status_code,
    )  # fmt: skip


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    log.error("Erro inesperado em %s %s", request.method, request.url.path, exc_info=exc)
    if _wants_json(request):
        return JSONResponse({"detail": "Erro interno"}, status_code=500)
    template = "partials/error.html" if request.headers.get("hx-request") else "error.html"
    log_file = settings.data_dir.resolve() / "logs" / "app.log"
    message = f"Algo deu errado. Os detalhes estão em {log_file}."
    return templates.TemplateResponse(
        request, template, {"message": message, "code": 500}, status_code=500
    )


@app.get("/health")
def health():
    try:
        with db.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {
        "app": "price-monitor",
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "scheduler": scheduler.scheduler.running,
        "version": __version__,
    }


def already_running() -> bool:
    try:
        response = httpx.get(f"http://127.0.0.1:{settings.app_port}/health", timeout=2)
        return response.json().get("app") == "price-monitor"
    except (httpx.HTTPError, ValueError):
        return False


def run() -> None:
    """Entrypoint `uv run price-monitor`. Uma instância só: se já estiver no ar, sai em paz."""
    setup_logging()
    if already_running():
        log.info("Price Monitor já está rodando na porta %s", settings.app_port)
        return
    import uvicorn

    uvicorn.run(app, host=settings.app_host, port=settings.app_port, log_config=None)


if __name__ == "__main__":
    run()
