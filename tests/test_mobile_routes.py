"""Testes da tela Aparelhos (celulares e outros PCs) e do pareamento."""

import json
from datetime import timedelta

import pytest
from selectolax.lexbor import LexborHTMLParser

from app.config import settings
from app.mobile import crypto, devices, sync
from app.models import MobileDevice, utcnow


class FakeService:
    """Sincronização falsa que só conta as chamadas.

    Attributes:
        started: Quantas vezes foi ligada.
        refreshed: Quantas vezes pediram para publicar de novo.
        running: Se está ligada.
    """

    def __init__(self):
        """Começa desligada e sem chamadas."""
        self.started = 0
        self.refreshed = 0
        self.running = False

    def start(self):
        """Conta e liga."""
        self.started += 1
        self.running = True

    def refresh(self):
        """Conta o pedido para publicar de novo."""
        self.refreshed += 1

    def stop(self):
        """Desliga."""
        self.running = False

    def status(self):
        """Estado fixo para a tela Aparelhos.

        Returns:
            Ligada ou não, com 3 de 4 relays conectados.
        """
        return {"running": self.running, "relays_connected": 3, "relays_total": 4}


@pytest.fixture
def service(monkeypatch):
    """Sincronização falsa no lugar da do app.

    Args:
        monkeypatch: Fixture do pytest para trocar o serviço.

    Returns:
        O serviço falso.
    """
    fake = FakeService()
    monkeypatch.setattr(sync, "service", fake)
    return fake


def _pair_phone(session, name="iPhone") -> MobileDevice:
    """Pareia um celular de teste.

    Args:
        session: Sessão do banco.
        name: Nome do celular.

    Returns:
        O aparelho pareado.
    """
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    secret = devices.secret_of(device)
    content = crypto.encrypt(secret, {"t": "hello", "name": name, "push": None})
    tags = [["d", crypto.channel_tag(secret, "hello")]]
    return devices.accept_hello(
        session, crypto.sign_event(phone, devices.KIND_STORED, tags, content)
    )


def _link_data(html: str) -> dict:
    """Dados do pareamento do link que está na página.

    Args:
        html: HTML da página com o QR code.

    Returns:
        Os dados decodificados do fragmento #p=.
    """
    link = html[html.index("#p=") + 3 :].split('"')[0]
    return json.loads(crypto.unb64url(link))


def test_menu_has_no_phone_page_apart_from_devices(client, service):
    """O menu não tem mais a tela Celular: celular e outro PC se conectam em Aparelhos."""
    page = LexborHTMLParser(client.get("/").text)

    hrefs = [a.attributes["href"] for a in page.css(".sidenav a")]
    assert "/mobile" not in hrefs
    assert "/devices" in hrefs


def test_old_phone_page_takes_you_to_devices(client, service):
    """Quem abre o endereço antigo da tela Celular cai em Aparelhos."""
    response = client.get("/mobile", follow_redirects=False)

    assert response.status_code in (302, 303, 307, 308)
    assert response.headers["location"] == "/devices"


def test_devices_page_starts_clean_with_the_add_button_in_the_header(client, service):
    """A tela Aparelhos abre só com o cabeçalho, o botão e a lista: o passo a passo vem com o QR."""
    page = LexborHTMLParser(client.get("/devices").text)

    button = page.css_first(".page-head button")
    assert "Adicionar aparelho" in button.text()
    assert page.css_first("#pairing").text().strip() == ""
    assert "Adicionar à Tela de Início" not in page.text()


def test_pairing_panel_explains_phone_and_other_pc_next_to_the_qr_code(client, service, session):
    """O painel do QR code explica o celular (iPhone e Android) e mostra o código do outro PC."""
    page = LexborHTMLParser(client.post("/mobile/pair").text)
    code = devices.connection_code(session, devices.waiting(session)[0])

    panel = page.css_first(".pairing-panel")
    assert panel.css_first(".qr svg") is not None
    titles = [h.text().strip() for h in panel.css(".pairing-way h3")]
    assert titles == ["Celular", "Outro PC"]
    assert "Adicionar à Tela de Início" in panel.text()
    assert "Instalar app" in panel.text()
    assert panel.css_first(".pairing-code").attributes["value"] == code
    assert panel.css_first("button.copy").text().strip() == "Copiar"


def test_waiting_pairing_refreshes_only_itself(client, service):
    """O QR code em espera se atualiza sem apagar o lugar onde a tela o mostra."""
    page = LexborHTMLParser(client.post("/mobile/pair").text)

    panel = page.css_first(".pairing-panel")
    assert panel.attributes["hx-target"] == "this"
    assert panel.attributes["hx-swap"] == "outerHTML"


def test_connect_button_shows_a_pairing_qr_code_and_starts_sync(client, service, session):
    """O botão "Adicionar aparelho" mostra o QR code e liga a sincronização."""
    response = client.post("/mobile/pair")

    assert response.status_code == 200
    assert "<svg" in response.text
    waiting = devices.waiting(session)
    assert len(waiting) == 1
    assert _link_data(response.text)["k"] == waiting[0].secret  # o link do QR, para copiar
    assert service.started == 1
    assert service.refreshed == 1


def test_pairing_status_says_waiting_then_connected(client, service, session):
    """A situação do pareamento diz "esperando" e depois "conectado"."""
    client.post("/mobile/pair")
    device = devices.waiting(session)[0]

    waiting = client.get(f"/mobile/pair/{device.id}")
    assert "Esperando" in waiting.text

    phone = crypto.Keys()
    secret = devices.secret_of(device)
    content = crypto.encrypt(secret, {"t": "hello", "name": "Android", "push": None})
    event = crypto.sign_event(
        phone, devices.KIND_STORED, [["d", crypto.channel_tag(secret, "hello")]], content
    )
    devices.accept_hello(session, event)

    done = client.get(f"/mobile/pair/{device.id}")
    assert "Android" in done.text
    assert "conectado" in done.text.lower()
    assert done.headers.get("HX-Trigger") == "mobile-devices-changed"


def test_expired_pairing_asks_for_a_new_qr_code(client, service, session):
    """Pareamento vencido pede um QR code novo, para celular ou outro PC."""
    device, _ = devices.start_pairing(session)
    device.expires_at = utcnow() - timedelta(minutes=1)
    session.add(device)
    session.commit()

    page = LexborHTMLParser(client.get(f"/mobile/pair/{device.id}").text)

    assert "venceu" in page.text()
    assert page.css_first("button").text().strip() == "Gerar código novo"


def test_menu_has_the_devices_page(client, service):
    """O menu tem a tela Aparelhos."""
    page = LexborHTMLParser(client.get("/").text)

    link = page.css_first('.sidenav a[href="/devices"]')
    assert link is not None
    assert "Aparelhos" in link.text()


def test_each_paired_phone_is_a_card_with_a_remove_button(client, service, session):
    """Cada celular pareado é um card com o botão Remover."""
    _pair_phone(session, "iPhone do Felipe")
    _pair_phone(session, "Android")
    devices.start_pairing(session)  # QR code ainda não lido: não é aparelho

    page = LexborHTMLParser(client.get("/devices").text)

    cards = page.css(".device-card")
    assert [c.css_first("h3").text().strip() for c in cards] == ["iPhone do Felipe", "Android"]
    for card in cards:
        assert [b.text().strip() for b in card.css("button")][-1] == "Remover"
        assert "Conectado em" in card.text()


def test_devices_page_without_devices_says_how_to_add_one(client, service):
    """Sem aparelhos, a tela Aparelhos diz como adicionar e não manda para outra tela."""
    page = client.get("/devices")

    assert page.status_code == 200
    assert "Nenhum aparelho conectado" in page.text
    assert "Adicionar aparelho" in page.text
    assert 'href="/mobile"' not in page.text


def test_devices_page_is_highlighted_in_the_menu(client, service):
    """A tela Aparelhos fica marcada no menu."""
    page = LexborHTMLParser(client.get("/devices").text)

    assert page.css_first('.sidenav a[aria-current="page"]').attributes["href"] == "/devices"


def test_removing_a_phone_forgets_it_and_updates_sync(client, service, session):
    """Remover um celular o esquece e atualiza a sincronização."""
    device = _pair_phone(session)

    response = client.post(f"/mobile/devices/{device.id}/delete", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/devices?msg=device_removed"
    assert devices.paired(session) == []
    assert service.refreshed == 1


def test_removing_unknown_phone_is_404(client, service):
    """Remover um celular que não existe dá 404."""
    assert client.post("/mobile/devices/999/delete").status_code == 404


def test_page_shows_relay_status(client, service, session):
    """A tela mostra o estado da conexão com os relays."""
    _pair_phone(session)
    service.running = True

    page = client.get("/devices")

    assert "3 de 4" in page.text


def test_selftest_checks_everything_the_installed_app_needs(client, service):
    """O autoteste confere tudo o que o app instalado precisa."""
    response = client.get("/mobile/selftest")

    assert response.status_code == 200
    report = response.json()
    assert report["ok"] is True
    assert set(report["checks"]) == {"crypto", "qrcode", "push", "webrtc"}
    assert all(v == "ok" for v in report["checks"].values())


def test_selftest_reports_what_failed(client, service, monkeypatch):
    """O autoteste informa o que falhou."""

    def broken(*args, **kwargs):
        """Simula uma biblioteca faltando.

        Args:
            *args: Ignorados.
            **kwargs: Ignorados.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("faltou a biblioteca")

    monkeypatch.setattr(crypto, "sign_event", broken)

    report = client.get("/mobile/selftest").json()

    assert report["ok"] is False
    assert "faltou a biblioteca" in report["checks"]["crypto"]


def test_app_start_turns_sync_on_only_with_paired_phones(engine, session, service, monkeypatch):
    """Ao abrir, o app só liga a sincronização se há celular pareado."""
    from fastapi.testclient import TestClient

    from app import db, scheduler
    from app.main import app

    monkeypatch.setattr(db, "is_migrated", lambda: True)
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "shutdown", lambda: None)

    with TestClient(app, base_url="http://127.0.0.1"):
        pass
    assert service.started == 0

    _pair_phone(session)
    with TestClient(app, base_url="http://127.0.0.1"):
        assert service.started == 1
    assert service.running is False


def test_pairing_link_in_page_opens_the_phone_app(client, service, monkeypatch, session):
    """O link do pareamento na página abre o app do celular."""
    monkeypatch.setattr(settings, "mobile_app_url", "https://exemplo.github.io/app/")

    text = client.post("/mobile/pair").text

    assert "https://exemplo.github.io/app/#p=" in text
    assert _link_data(text)["pc"] == devices.identity(session).keys.public


def test_device_list_refreshes_after_pairing(client, service, session):
    """A lista de Aparelhos se atualiza sozinha depois do pareamento."""
    page = LexborHTMLParser(client.get("/devices").text)
    section = page.css_first("[hx-trigger='mobile-devices-changed from:body']")

    assert section.attributes["hx-get"] == "/devices"
    assert section.attributes["hx-select"] == f"#{section.attributes['id']}"


def test_pairing_done_offers_to_add_another_device(client, service, session):
    """Pareamento concluído diz quem conectou e oferece adicionar outro."""
    device = _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get(f"/mobile/pair/{device.id}").text)

    assert "iPhone conectado" in page.text()
    button = page.css_first("button")
    assert button.text().strip() == "Adicionar outro"
    assert button.attributes["hx-target"] == "#pairing"


def test_remove_button_reloads_the_devices_page(client, service, session):
    """O botão Remover recarrega a tela Aparelhos."""
    device = _pair_phone(session)

    response = client.post(f"/mobile/devices/{device.id}/delete", headers={"HX-Request": "true"})

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/devices?msg=device_removed"


def test_devices_page_has_an_add_button_that_shows_the_pairing_qr_code(client, service):
    """A tela Aparelhos tem um botão que mostra o QR code do pareamento."""
    page = LexborHTMLParser(client.get("/devices").text)

    button = page.css_first(".page-head button")
    assert "Adicionar aparelho" in button.text()
    assert button.attributes["hx-post"] == "/mobile/pair"
    assert button.attributes["hx-target"] == "#pairing"


def test_cards_refresh_when_a_phone_is_added_from_the_devices_page(client, service, session):
    """Os cards se atualizam quando um celular é adicionado pela tela Aparelhos."""
    _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get("/devices").text)
    section = page.css_first("[hx-trigger='mobile-devices-changed from:body']")

    assert section.attributes["hx-get"] == "/devices"
    assert section.attributes["hx-select"] == f"#{section.attributes['id']}"
    assert section.css_first(".device-card h3").text().strip() == "iPhone"


def test_qr_code_scales_to_the_screen_width():
    """O QR code não tem tamanho fixo: cabe na tela do celular e a tela do PC limita pelo CSS."""
    from app.web.mobile import qr_svg

    svg = LexborHTMLParser(qr_svg("https://exemplo.github.io/app/#p=abc")).css_first("svg")

    assert svg.attributes.get("viewBox")
    assert "width" not in svg.attributes


def test_each_device_card_has_a_rename_button(client, service, session):
    """Cada card tem um botão para dar um apelido ao aparelho."""
    device = _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get("/devices").text)

    button = page.css_first('.device-card button[aria-label="Renomear iPhone"]')
    assert button.attributes["hx-get"] == f"/mobile/devices/{device.id}/rename"
    assert button.attributes["hx-target"] == "closest .device-card"


def test_rename_form_shows_the_nickname_and_the_device_name(client, service, session):
    """O formulário traz o apelido atual e lembra o nome que o aparelho mandou."""
    device = _pair_phone(session, "iPhone")
    devices.rename(session, device.id, "Celular da Ana")

    page = LexborHTMLParser(client.get(f"/mobile/devices/{device.id}/rename").text)

    form = page.css_first(".device-card form")
    assert form.attributes["hx-post"] == f"/mobile/devices/{device.id}/rename"
    field = form.css_first('input[name="nickname"]')
    assert field.attributes["value"] == "Celular da Ana"
    assert field.attributes["placeholder"] == "iPhone"
    assert [b.text().strip() for b in form.css("button")] == ["Salvar", "Cancelar"]


def test_saving_a_nickname_shows_it_on_the_card(client, service, session):
    """Salvar o apelido mostra o card com o apelido e, embaixo, o nome do aparelho."""
    device = _pair_phone(session, "iPhone")

    page = LexborHTMLParser(
        client.post(f"/mobile/devices/{device.id}/rename", data={"nickname": "iPhone da Ana"}).text
    )

    card = page.css_first(".device-card")
    assert card.css_first("h3").text().strip() == "iPhone da Ana"
    assert card.css_first(".device-model").text().strip() == "iPhone"
    session.refresh(device)
    assert device.nickname == "iPhone da Ana"


def test_devices_page_shows_nicknames(client, service, session):
    """A lista mostra o apelido como título e confirma a remoção pelo apelido."""
    device = _pair_phone(session, "iPhone")
    _pair_phone(session, "iPhone")
    devices.rename(session, device.id, "iPhone da Ana")

    page = LexborHTMLParser(client.get("/devices").text)

    cards = page.css(".device-card")
    assert [c.css_first("h3").text().strip() for c in cards] == ["iPhone da Ana", "iPhone"]
    assert cards[1].css_first(".device-model") is None  # sem apelido, não repete o nome
    remove = cards[0].css("button")[-1]
    assert remove.attributes["data-confirm-title"] == "Remover iPhone da Ana?"


def test_cancel_rename_brings_the_card_back(client, service, session):
    """Cancelar volta ao card como estava."""
    device = _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get(f"/mobile/devices/{device.id}/card").text)

    assert page.css_first(".device-card h3").text().strip() == "iPhone"
    assert page.css_first(".device-card form") is None


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/mobile/devices/999/rename"), ("get", "/mobile/devices/999/card"),
     ("post", "/mobile/devices/999/rename")],
)  # fmt: skip
def test_rename_of_unknown_device_is_404(client, service, method, path):
    """Renomear um aparelho que não existe dá 404."""
    if method == "post":
        response = client.post(path, data={"nickname": "x"})
    else:
        response = client.get(path)

    assert response.status_code == 404


def test_card_buttons_do_not_inherit_the_list_refresh(client, service, session):
    """Os botões do card não herdam o hx-select da lista: senão o card some ao renomear."""
    _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get("/devices").text)
    section = page.css_first("[hx-trigger='mobile-devices-changed from:body']")

    assert section.attributes.get("hx-disinherit") == "*"
