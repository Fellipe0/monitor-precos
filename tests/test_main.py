"""Ciclo de vida do app, páginas de erro e o entrypoint de linha de comando."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main


def test_startup_refuses_unmigrated_database(engine, monkeypatch):
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main.db, "is_migrated", lambda: False)
    with pytest.raises(RuntimeError, match="não está migrado"):
        with TestClient(main.app, base_url="http://127.0.0.1"):
            pass


def test_startup_seeds_stores_and_runs_scheduler(engine, monkeypatch):
    events = []
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main.db, "is_migrated", lambda: True)
    monkeypatch.setattr(main.scheduler, "start", lambda: events.append("start"))
    monkeypatch.setattr(main.scheduler, "shutdown", lambda: events.append("stop"))
    monkeypatch.setattr(main, "_sync_serpapi_usage", lambda: events.append("serpapi"))
    with TestClient(main.app, base_url="http://127.0.0.1") as client:
        assert client.get("/health").json()["db"] is True
    assert events[0] == "start" and events[-1] == "stop" and "serpapi" in events
    from sqlmodel import Session, select

    from app.models import Store

    with Session(engine) as session:
        assert len(session.exec(select(Store)).all()) == 5


def test_sync_serpapi_usage_uses_new_session(engine, monkeypatch):
    seen = []
    monkeypatch.setattr(main.serpapi_shopping, "sync_usage", lambda session: seen.append(session))
    main._sync_serpapi_usage()
    assert len(seen) == 1


def test_health_reports_broken_database(client, monkeypatch):
    class Broken:
        def connect(self):
            raise OSError("disco cheio")

    monkeypatch.setattr(main.db, "engine", Broken())
    body = client.get("/health").json()
    assert body["status"] == "degraded" and body["db"] is False


@pytest.fixture
def boom_client(client):
    """Rota que quebra de propósito, para ver a página de erro inesperado."""

    @main.app.get("/teste-erro")
    def boom():
        raise ValueError("falha")

    @main.app.get("/api/teste-erro")
    def boom_api():
        raise ValueError("falha")

    raising = TestClient(main.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    yield raising
    main.app.router.routes[:] = [
        r for r in main.app.router.routes if getattr(r, "path", "") not in
        ("/teste-erro", "/api/teste-erro")
    ]  # fmt: skip


def test_unexpected_error_page_points_to_log(boom_client):
    response = boom_client.get("/teste-erro")
    assert response.status_code == 500
    assert "Algo deu errado" in response.text and "app.log" in response.text


def test_unexpected_error_in_htmx_returns_partial(boom_client):
    response = boom_client.get("/teste-erro", headers={"hx-request": "true"})
    assert response.status_code == 500
    assert "<html" not in response.text.lower()


def test_unexpected_error_in_api_is_json(boom_client):
    response = boom_client.get("/api/teste-erro")
    assert response.status_code == 500
    assert response.json() == {"detail": "Erro interno"}


def test_http_error_as_json_when_asked(client):
    response = client.get("/nao-existe", headers={"accept": "application/json"})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_post_from_same_origin_passes_middleware(client):
    response = client.post("/nao-existe", headers={"origin": "http://127.0.0.1:8765"})
    assert response.status_code != 403


def _mock_httpx_get(monkeypatch, handler):
    def get(url, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return c.get(url)

    monkeypatch.setattr(main.httpx, "get", get)


def test_already_running_detects_our_app(monkeypatch):
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, json={"app": "price-monitor"}))
    assert main.already_running()


def test_already_running_ignores_other_apps_and_errors(monkeypatch):
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, text="não é json"))
    assert not main.already_running()
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, json={"app": "outro"}))
    assert not main.already_running()

    def refused(request):
        raise httpx.ConnectError("recusado")

    _mock_httpx_get(monkeypatch, refused)
    assert not main.already_running()


def test_run_exits_quietly_when_already_running(monkeypatch):
    import uvicorn

    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "already_running", lambda: True)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("subiu outro servidor"))
    main.run()


def test_run_starts_uvicorn_on_local_host(monkeypatch):
    import uvicorn

    calls = []
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "already_running", lambda: False)
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: calls.append(k))
    main.run()
    assert calls[0]["host"] == "127.0.0.1" and calls[0]["port"] == main.settings.app_port
