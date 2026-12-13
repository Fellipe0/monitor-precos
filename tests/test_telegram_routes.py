"""Tela Telegram: cadastrar, listar e remover canais."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import TelegramChannel
from app.services import telegram
from app.sources.telegram import ChannelError, ChannelPage, Message


@pytest.fixture
def preview(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Prévia falsa: todo canal existe, menos o @canal_privado.

    Args:
        monkeypatch: Fixture do pytest.

    Returns:
        Os canais lidos, na ordem.
    """
    read = []

    def fake(name: str) -> ChannelPage:
        """Devolve uma prévia com duas mensagens.

        Args:
            name: Nome do canal.

        Returns:
            A prévia.

        Raises:
            ChannelError: Para o @canal_privado.
        """
        read.append(name)
        if name == "canal_privado":
            raise ChannelError("O canal @canal_privado não existe ou não tem prévia pública.")
        return ChannelPage(name, "Promoções Teste", [Message(7, f"https://t.me/{name}/7")])

    monkeypatch.setattr(telegram.source, "read", fake)
    return read


def test_telegram_screen_explains_and_lists_the_channels(
    client: TestClient, session: Session
) -> None:
    """A tela explica o que o app faz e mostra cada canal com a última leitura."""
    assert "Nenhum canal cadastrado" in client.get("/telegram").text
    session.add(TelegramChannel(name="promocoes_teste", title="Promoções Teste", offers_found=3))
    session.add(TelegramChannel(name="canal_quebrado", title="Quebrado", last_error="HTTP 503"))
    session.commit()
    page = client.get("/telegram").text
    assert "Promoções Teste" in page and "@promocoes_teste" in page
    assert "3 ofertas" in page
    assert "HTTP 503" in page
    assert 'href="/telegram"' in page  # no menu


def test_adding_a_channel_from_the_screen(
    client: TestClient, session: Session, preview: list[str]
) -> None:
    """O canal digitado é conferido no Telegram e aparece na lista."""
    response = client.post("/telegram/channels", data={"channel": "https://t.me/promocoes_teste"})
    assert response.status_code == 200
    assert "Canal @promocoes_teste adicionado" in response.text
    assert 'href="https://t.me/s/promocoes_teste"' in response.text
    channel = session.exec(select(TelegramChannel)).one()
    assert channel.last_message_id == 7
    assert preview == ["promocoes_teste"]


def test_channel_that_cannot_be_added_shows_why_and_keeps_what_was_typed(
    client: TestClient, session: Session, preview: list[str]
) -> None:
    """Canal sem prévia pública não entra, e a tela diz o motivo."""
    response = client.post("/telegram/channels", data={"channel": "@canal_privado"})
    assert "não tem prévia pública" in response.text
    assert 'value="@canal_privado"' in response.text
    assert session.exec(select(TelegramChannel)).all() == []


def test_removing_a_channel_from_the_screen(
    client: TestClient, session: Session, preview: list[str]
) -> None:
    """Remover tira o canal da lista."""
    client.post("/telegram/channels", data={"channel": "promocoes_teste"})
    channel = session.exec(select(TelegramChannel)).one()
    response = client.post(f"/telegram/channels/{channel.id}/delete")
    assert response.status_code == 200
    assert "Canal removido" in response.text
    assert "@promocoes_teste" not in response.text
    session.expire_all()
    assert session.exec(select(TelegramChannel)).all() == []
