"""Telas do modo "outro PC" e o repasse das páginas para o PC principal.

Sem rede: um Link falso fica no lugar do de verdade.
"""

import pytest

from app import scheduler
from app.mobile import devices, link, sync, tunnel
from helpers import make_product


class FakeLink:
    """Link falso: registra os pedidos e devolve uma página do principal.

    Attributes:
        active: Se há um principal configurado.
        state: Estado da ligação, como no Link.
        server_name: Nome do principal.
        connected_with: (código, nome) da última conexão.
        started: Quantas vezes a ligação foi ligada.
        disconnected: Quantas vezes a ligação foi desfeita.
        requests: Pedidos recebidos: (método, caminho, cabeçalhos, corpo).
        reply: Resposta devolvida a todo pedido.
        error: Erro levantado no lugar da resposta, se houver.
    """

    def __init__(self, active=False):
        """Começa sem pedidos.

        Args:
            active: Se já começa ligado a um principal.
        """
        self.active = active
        self.state = "connected" if active else "off"
        self.server_name = "PC-SALA"
        self.connected_with = None
        self.started = 0
        self.disconnected = 0
        self.requests = []
        self.reply = tunnel.Reply(
            200,
            [("content-type", "text/html; charset=utf-8"), ("hx-trigger", "x")],
            b'<html><body><div class="shell"><main class="content"><h1>Do principal</h1>'
            b"</main></div></body></html>",
        )
        self.error = None

    def connect(self, code, name):
        """Confere o código e registra a conexão.

        Args:
            code: Código de conexão.
            name: Nome deste PC.
        """
        link.parse_code(code)
        self.connected_with = (code, name)
        self.active = True
        self.state = "connecting"

    def disconnect(self):
        """Registra a desconexão."""
        self.disconnected += 1
        self.active = False
        self.state = "off"

    def start(self):
        """Conta mais uma vez que a ligação foi ligada."""
        self.started += 1

    def stop(self):
        """Não faz nada."""
        pass

    def status(self):
        """Situação da ligação.

        Returns:
            O estado, o nome do principal e se há principal configurado.
        """
        return {"state": self.state, "server_name": self.server_name, "active": self.active}

    async def fetch(self, method, path, headers=None, body=b"", **_):
        """Registra o pedido e devolve a resposta (ou levanta o erro) posta pelo teste.

        Args:
            method: Método HTTP.
            path: Caminho com a query string.
            headers: Cabeçalhos do pedido.
            body: Corpo do pedido.
            **_: Prazos (ignorados).

        Returns:
            A resposta posta em `reply`.

        Raises:
            Exception: O erro posto em `error`, se houver.
        """
        self.requests.append((method, path, dict(headers or {}), body))
        if self.error:
            raise self.error
        return self.reply


@pytest.fixture
def fake_link(monkeypatch):
    """Troca a ligação com o principal por um Link falso.

    Args:
        monkeypatch: Fixture do pytest para trocar link.service.

    Returns:
        O Link falso.
    """
    fake = FakeLink()
    monkeypatch.setattr(link, "service", fake)
    return fake


@pytest.fixture
def fake_sync(monkeypatch):
    """Troca a sincronização com o celular por uma falsa.

    Args:
        monkeypatch: Fixture do pytest para trocar sync.service.

    Returns:
        A sincronização falsa.
    """
    from test_mobile_routes import FakeService

    fake = FakeService()
    monkeypatch.setattr(sync, "service", fake)
    return fake


def _valid_code(session) -> str:
    """Cria um código de conexão válido.

    Args:
        session: Sessão do banco.

    Returns:
        O código (PM1-...).
    """
    device, _ = devices.start_pairing(session)
    return devices.connection_code(session, device)


def test_menu_has_the_other_pc_page(client, fake_link, fake_sync):
    """O menu tem a tela "Outro PC"."""
    assert 'href="/client"' in client.get("/").text


def test_not_connected_pages_are_this_pc_own(client, session, fake_link, fake_sync):
    """Sem principal, as páginas mostram os dados deste PC."""
    make_product(session, title="Produto local")

    page = client.get("/")

    assert "Produto local" in page.text
    assert fake_link.requests == []


def test_connected_every_page_comes_from_the_main_pc(client, fake_link, fake_sync):
    """Ligado a um principal, toda página vem dele, com cabeçalhos e query string."""
    fake_link.active = True

    page = client.get("/products/3?aba=1", headers={"hx-request": "true"})

    assert page.status_code == 200
    assert "Do principal" in page.text
    method, path, headers, _ = fake_link.requests[0]
    assert (method, path) == ("GET", "/products/3?aba=1")
    assert headers["hx-request"] == "true"
    assert page.headers["hx-trigger"] == "x"


def test_connected_page_shows_which_main_pc_and_how_to_leave(client, fake_link, fake_sync):
    """Página do principal mostra de qual PC ela é e o caminho para sair."""
    fake_link.active = True

    page = client.get("/")

    assert "PC-SALA" in page.text
    assert 'href="/client"' in page.text


def test_connected_form_goes_to_the_main_pc(client, fake_link, fake_sync):
    """Formulário enviado vai para o principal e o redirecionamento volta como veio."""
    fake_link.active = True
    fake_link.reply = tunnel.Reply(303, [("location", "/?msg=paused")], b"")

    response = client.post("/products/1/status", data={"status": "paused"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/?msg=paused"
    method, path, headers, body = fake_link.requests[0]
    assert (method, path, body) == ("POST", "/products/1/status", b"status=paused")
    assert headers["content-type"] == "application/x-www-form-urlencoded"


def test_connected_this_pc_keeps_its_own_screen_health_files_and_update(
    client, fake_link, fake_sync
):
    """Ligado, este PC mantém a tela "Outro PC", /health, arquivos e atualização próprios."""
    fake_link.active = True

    assert client.get("/client").status_code == 200
    assert client.get("/health").json()["app"] == "price-monitor"
    assert client.get("/static/app.css").status_code == 200
    client.get("/update")

    assert fake_link.requests == []


def test_main_pc_unreachable_shows_what_to_do(client, fake_link, fake_sync):
    """Principal fora do ar mostra o aviso com "Tentar de novo" e "Desconectar"."""
    fake_link.active = True
    fake_link.state = "offline"
    fake_link.error = link.Unavailable("sem resposta")

    page = client.get("/")

    assert page.status_code == 503
    assert "PC-SALA" in page.text
    assert "Tentar de novo" in page.text
    assert "Desconectar" in page.text


def test_main_pc_unreachable_on_a_button_reloads_the_whole_page(client, fake_link, fake_sync):
    """Principal fora do ar ao clicar num botão recarrega a página inteira."""
    fake_link.active = True
    fake_link.error = link.Unavailable("sem resposta")

    response = client.post("/products/1/status", headers={"hx-request": "true"})

    assert response.headers.get("hx-refresh") == "true"


def test_removed_by_the_main_pc_says_so(client, fake_link, fake_sync):
    """PC removido pelo principal avisa que foi removido."""
    fake_link.active = True
    fake_link.state = "removed"
    fake_link.error = link.Removed()

    page = client.get("/")

    assert "removeu este PC" in page.text


def test_other_pc_page_asks_for_the_code(client, fake_link, fake_sync):
    """A tela "Outro PC" pede o código de conexão."""
    page = client.get("/client")

    assert page.status_code == 200
    assert 'name="code"' in page.text


def test_connecting_with_a_valid_code(client, session, fake_link, fake_sync):
    """Código válido (com espaços em volta) conecta com o nome digitado."""
    code = _valid_code(session)

    response = client.post("/client/connect", data={"code": f"  {code}\n", "name": "Notebook"})

    assert response.status_code == 200
    assert fake_link.connected_with == (code, "Notebook")
    assert "Conectando" in response.text


def test_connecting_without_a_name_uses_the_computer_name(
    client, session, fake_link, fake_sync, monkeypatch
):
    """Sem nome digitado, conecta com o nome do computador."""
    monkeypatch.setattr(link.socket, "gethostname", lambda: "DESKTOP-ABC")

    client.post("/client/connect", data={"code": _valid_code(session), "name": " "})

    assert fake_link.connected_with[1] == "DESKTOP-ABC"


def test_wrong_code_explains(client, fake_link, fake_sync):
    """Código errado explica o problema e não conecta."""
    response = client.post("/client/connect", data={"code": "qualquer coisa", "name": "X"})

    assert "Código inválido" in response.text
    assert fake_link.connected_with is None


def test_connection_status_while_connecting_and_when_done(client, fake_link, fake_sync):
    """A situação se atualiza sozinha enquanto conecta e para quando conectou."""
    fake_link.active = True
    fake_link.state = "connecting"
    waiting = client.get("/client/status")
    fake_link.state = "connected"
    done = client.get("/client/status")

    assert 'hx-trigger="every 2s"' in waiting.text
    assert "every 2s" not in done.text
    assert "PC-SALA" in done.text


def test_disconnect_returns_to_this_pc_own_data(client, fake_link, fake_sync):
    """Desconectar volta para os dados deste PC, na tela "Outro PC"."""
    fake_link.active = True

    response = client.post("/client/disconnect", follow_redirects=False)

    assert fake_link.disconnected == 1
    assert response.status_code == 303
    assert response.headers["location"] == "/client"


def test_devices_page_lists_computers_apart_from_phones(client, session, fake_sync):
    """A tela Aparelhos lista os computadores separados dos celulares."""
    from test_mobile_routes import _pair_phone

    _pair_phone(session, name="iPhone")
    pc = _pair_phone(session, name="Notebook")
    pc.kind = "pc"
    session.add(pc)
    session.commit()

    page = client.get("/devices").text

    assert "Notebook" in page and "iPhone" in page
    assert page.index("Computadores") < page.index("Notebook")


def test_pairing_shows_the_code_for_another_pc(client, session, fake_sync):
    """O pareamento também mostra o código para outro PC."""
    response = client.post("/mobile/pair")

    device = devices.waiting(session)[0]
    assert devices.connection_code(session, device) in response.text


def test_this_pc_stops_its_own_checks_while_using_the_main_pc(monkeypatch, fake_link):
    """Usando um principal, este PC não faz as próprias verificações."""
    calls = []
    monkeypatch.setattr(scheduler.monitor, "check_all", lambda: calls.append("check"))
    monkeypatch.setattr(scheduler.monitor, "weekly_rediscovery", lambda: calls.append("week"))
    fake_link.active = True

    scheduler.run_check_all()
    scheduler.run_weekly_rediscovery()

    assert calls == []


def test_lifespan_reopens_the_link_to_the_main_pc(fake_link, fake_sync, engine, monkeypatch):
    """Ao abrir o app, a ligação salva com o principal é retomada."""
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main.db, "is_migrated", lambda: True)
    monkeypatch.setattr(main.scheduler, "start", lambda: None)
    monkeypatch.setattr(main.scheduler, "shutdown", lambda: None)
    monkeypatch.setattr(main, "_sync_serpapi_usage", lambda: None)
    fake_link.active = True

    with TestClient(main.app, base_url="http://127.0.0.1"):
        pass

    assert fake_link.started == 1
