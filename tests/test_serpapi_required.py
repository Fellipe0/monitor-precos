"""Sem nenhuma chave da SerpApi, o app abre com uma modal que exige a chave."""

import httpx
import pytest

from app.models import SerpApiKey
from app.sources import serpapi_shopping

MODAL = 'id="serpapi-required-modal"'


def _serpapi_answers(monkeypatch, handler) -> None:
    """Faz a SerpApi responder com o `handler` dado.

    Args:
        monkeypatch: Fixture do pytest para trocar o cliente HTTP.
        handler: Função que recebe a requisição e devolve a resposta.
    """
    monkeypatch.setattr(
        serpapi_shopping, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )


def _accepts(request):  # a SerpApi aceita a chave: 3 buscas usadas no mês
    """A SerpApi aceita a chave: 3 buscas usadas no mês.

    Args:
        request: Requisição feita.

    Returns:
        Resposta 200 com o uso do mês.
    """
    return httpx.Response(200, json={"this_month_usage": 3})


@pytest.mark.parametrize("page", ["/", "/stores", "/trash"])
def test_without_key_every_page_opens_the_required_modal(client, page):
    """Sem chave, toda página abre a janela que pede uma."""
    html = client.get(page).text
    assert MODAL in html
    assert "data-open-on-load" in html  # abre sozinha ao carregar a página
    assert 'href="https://serpapi.com"' in html  # link para criar a conta e pegar a chave
    assert 'hx-post="/serpapi/required"' in html


def test_required_modal_cannot_be_closed_without_a_key(client):
    """A janela obrigatória não tem como ser fechada sem uma chave."""
    html = client.get("/").text
    modal = html[html.index(MODAL) : html.index("</dialog>", html.index(MODAL))]
    assert 'aria-label="Fechar"' not in modal
    assert 'method="dialog"' not in modal  # nenhum botão que feche a modal
    assert "Cancelar" not in modal


def test_required_modal_has_a_blurred_backdrop(client):
    """A janela obrigatória deixa o fundo desfocado."""
    css = client.get("/static/app.css").text
    rule = css[css.index("#serpapi-required-modal::backdrop") :]
    assert "backdrop-filter: blur(" in rule[: rule.index("}")]


def test_with_a_key_the_modal_does_not_show(client, session):
    """Com uma chave cadastrada, a janela não aparece."""
    session.add(SerpApiKey(key="chave-salva-000001"))
    session.commit()
    assert MODAL not in client.get("/").text


def test_valid_key_is_saved_and_the_page_reloads(client, session, monkeypatch):
    """Chave válida é salva sem espaços e a página recarrega."""
    _serpapi_answers(monkeypatch, _accepts)
    answer = client.post("/serpapi/required", data={"key": "  chave-nova-000001 "})
    assert answer.status_code == 200
    assert answer.headers["HX-Refresh"] == "true"
    assert [k.key for k in serpapi_shopping.keys(session)] == ["chave-nova-000001"]
    assert MODAL not in client.get("/").text


def test_refused_key_keeps_the_modal_with_the_error(client, session, monkeypatch):
    """Chave recusada pela SerpApi mantém a janela, com o erro."""
    _serpapi_answers(monkeypatch, lambda request: httpx.Response(401, json={"error": "Invalid"}))
    answer = client.post("/serpapi/required", data={"key": "chave-errada-000001"})
    assert answer.status_code == 200
    assert "HX-Refresh" not in answer.headers
    assert "recusou essa chave" in answer.text
    assert 'hx-post="/serpapi/required"' in answer.text  # o formulário volta para tentar de novo
    assert 'href="https://serpapi.com"' in answer.text
    assert serpapi_shopping.keys(session) == []


def test_badly_formatted_key_shows_the_error(client, session):
    """Chave fora do formato mostra o erro e não é salva."""
    answer = client.post("/serpapi/required", data={"key": "x"})
    assert "não parece" in answer.text and "HX-Refresh" not in answer.headers
    assert serpapi_shopping.keys(session) == []


def test_key_is_saved_even_without_internet(client, session, monkeypatch):
    """Sem internet, a chave é salva para ser conferida depois."""

    def offline(request):
        """Simula o serviço fora do ar.

        Args:
            request: Requisição feita.

        Raises:
            httpx.ConnectError: Sempre.
        """
        raise httpx.ConnectError("sem rede", request=request)

    _serpapi_answers(monkeypatch, offline)
    answer = client.post("/serpapi/required", data={"key": "chave-offline-000001"})
    assert answer.headers["HX-Refresh"] == "true"
    assert len(serpapi_shopping.keys(session)) == 1
