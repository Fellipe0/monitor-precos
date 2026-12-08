"""Ciclo de vida do app, páginas de erro e o entrypoint de linha de comando."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main


def test_startup_refuses_unmigrated_database(engine, monkeypatch):
    """O servidor não sobe com o banco fora da última migration."""
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main.db, "is_migrated", lambda: False)
    with pytest.raises(RuntimeError, match="não está migrado"):
        with TestClient(main.app, base_url="http://127.0.0.1"):
            pass


def test_startup_seeds_stores_and_runs_scheduler(engine, monkeypatch):
    """Ao subir, o servidor cria as lojas e liga o agendador; ao parar, desliga."""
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
    """A atualização do uso da SerpApi abre a própria sessão."""
    seen = []
    monkeypatch.setattr(main.serpapi_shopping, "sync_usage", lambda session: seen.append(session))
    main._sync_serpapi_usage()
    assert len(seen) == 1


def test_health_reports_broken_database(client, monkeypatch):
    """/health informa banco quebrado como "degraded"."""

    class Broken:
        """Engine que não conecta."""

        def connect(self):
            """Simula o disco cheio.

            Raises:
                OSError: Sempre.
            """
            raise OSError("disco cheio")

    monkeypatch.setattr(main.db, "engine", Broken())
    body = client.get("/health").json()
    assert body["status"] == "degraded" and body["db"] is False


@pytest.fixture
def boom_client(client):
    """Rotas que quebram de propósito, para ver a página de erro inesperado.

    Args:
        client: Cliente do app (prepara o banco do teste).

    Yields:
        Cliente que devolve o erro 500 em vez de levantar a exceção.
    """

    @main.app.get("/teste-erro")
    def boom():
        """Rota de página que quebra.

        Raises:
            ValueError: Sempre.
        """
        raise ValueError("falha")

    @main.app.get("/api/teste-erro")
    def boom_api():
        """Rota de API que quebra.

        Raises:
            ValueError: Sempre.
        """
        raise ValueError("falha")

    raising = TestClient(main.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    yield raising
    main.app.router.routes[:] = [
        r for r in main.app.router.routes if getattr(r, "path", "") not in
        ("/teste-erro", "/api/teste-erro")
    ]  # fmt: skip


def test_unexpected_error_page_points_to_log(boom_client):
    """Erro inesperado mostra a página que aponta para o log."""
    response = boom_client.get("/teste-erro")
    assert response.status_code == 500
    assert "Algo deu errado" in response.text and "app.log" in response.text


def test_unexpected_error_in_htmx_returns_partial(boom_client):
    """Erro inesperado num pedido HTMX devolve só o trecho, sem a página."""
    response = boom_client.get("/teste-erro", headers={"hx-request": "true"})
    assert response.status_code == 500
    assert "<html" not in response.text.lower()


def test_unexpected_error_in_api_is_json(boom_client):
    """Erro inesperado na API é JSON."""
    response = boom_client.get("/api/teste-erro")
    assert response.status_code == 500
    assert response.json() == {"detail": "Erro interno"}


def test_http_error_as_json_when_asked(client):
    """Erro HTTP vira JSON quando o cliente pede JSON."""
    response = client.get("/nao-existe", headers={"accept": "application/json"})
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_post_from_same_origin_passes_middleware(client):
    """Formulário vindo do próprio app passa pela checagem de origem."""
    response = client.post("/nao-existe", headers={"origin": "http://127.0.0.1:8765"})
    assert response.status_code != 403


def _mock_httpx_get(monkeypatch, handler):
    """Faz httpx.get do app responder com o `handler` dado.

    Args:
        monkeypatch: Fixture do pytest para trocar httpx.get.
        handler: Função que recebe a requisição e devolve a resposta.
    """

    def get(url, **kwargs):
        """GET pelo transporte simulado.

        Args:
            url: Endereço.
            **kwargs: Ignorados.

        Returns:
            A resposta do `handler`.
        """
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return c.get(url)

    monkeypatch.setattr(main.httpx, "get", get)


def test_already_running_detects_our_app(monkeypatch):
    """Detecta o Price Monitor já no ar pela resposta do /health."""
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, json={"app": "price-monitor"}))
    assert main.already_running()


def test_already_running_ignores_other_apps_and_errors(monkeypatch):
    """Outro app na porta, resposta estranha ou recusa não contam como já no ar."""
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, text="não é json"))
    assert not main.already_running()
    _mock_httpx_get(monkeypatch, lambda r: httpx.Response(200, json={"app": "outro"}))
    assert not main.already_running()

    def refused(request):
        """Simula a porta fechada.

        Args:
            request: Requisição feita.

        Raises:
            httpx.ConnectError: Sempre.
        """
        raise httpx.ConnectError("recusado")

    _mock_httpx_get(monkeypatch, refused)
    assert not main.already_running()


def test_run_exits_quietly_when_already_running(monkeypatch):
    """Com o app já no ar, `run` sai sem subir outro servidor."""
    import uvicorn

    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "already_running", lambda: True)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("subiu outro servidor"))
    main.run()


def test_run_starts_uvicorn_on_local_host(monkeypatch):
    """`run` sobe o Uvicorn no endereço e porta configurados."""
    import uvicorn

    calls = []
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "already_running", lambda: False)
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: calls.append(k))
    main.run()
    assert calls[0]["host"] == "127.0.0.1" and calls[0]["port"] == main.settings.app_port
