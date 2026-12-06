import json
from datetime import timedelta

import pytest
from selectolax.lexbor import LexborHTMLParser

from app.config import settings
from app.mobile import crypto, devices, sync
from app.models import MobileDevice, utcnow


class FakeService:
    def __init__(self):
        self.started = 0
        self.refreshed = 0
        self.running = False

    def start(self):
        self.started += 1
        self.running = True

    def refresh(self):
        self.refreshed += 1

    def stop(self):
        self.running = False

    def status(self):
        return {"running": self.running, "relays_connected": 3, "relays_total": 4}


@pytest.fixture
def service(monkeypatch):
    fake = FakeService()
    monkeypatch.setattr(sync, "service", fake)
    return fake


def _pair_phone(session, name="iPhone") -> MobileDevice:
    device, _ = devices.start_pairing(session)
    phone = crypto.Keys()
    secret = devices.secret_of(device)
    content = crypto.encrypt(secret, {"t": "hello", "name": name, "push": None})
    tags = [["d", crypto.channel_tag(secret, "hello")]]
    return devices.accept_hello(
        session, crypto.sign_event(phone, devices.KIND_STORED, tags, content)
    )


def _link_data(html: str) -> dict:
    link = html[html.index("#p=") + 3 :].split('"')[0]
    return json.loads(crypto.unb64url(link))


def test_menu_has_the_phone_page(client, service):
    page = client.get("/")

    assert 'href="/mobile"' in page.text


def test_phone_page_shows_how_to_install_the_app(client, service, monkeypatch):
    monkeypatch.setattr(settings, "mobile_app_url", "https://exemplo.github.io/app/")

    page = client.get("/mobile")

    assert page.status_code == 200
    assert "https://exemplo.github.io/app/" in page.text
    assert "<svg" in page.text  # QR code para abrir o app no celular
    assert "Conectar celular" in page.text


def test_connect_button_shows_a_pairing_qr_code_and_starts_sync(client, service, session):
    response = client.post("/mobile/pair")

    assert response.status_code == 200
    assert "<svg" in response.text
    waiting = devices.waiting(session)
    assert len(waiting) == 1
    assert _link_data(response.text)["k"] == waiting[0].secret  # o link do QR, para copiar
    assert service.started == 1
    assert service.refreshed == 1


def test_pairing_status_says_waiting_then_connected(client, service, session):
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
    device, _ = devices.start_pairing(session)
    device.expires_at = utcnow() - timedelta(minutes=1)
    session.add(device)
    session.commit()

    page = client.get(f"/mobile/pair/{device.id}")

    assert "venceu" in page.text


def test_menu_has_the_devices_page(client, service):
    page = LexborHTMLParser(client.get("/").text)

    link = page.css_first('.sidenav a[href="/devices"]')
    assert link is not None
    assert "Aparelhos" in link.text()


def test_each_paired_phone_is_a_card_with_a_remove_button(client, service, session):
    _pair_phone(session, "iPhone do Felipe")
    _pair_phone(session, "Android")
    devices.start_pairing(session)  # QR code ainda não lido: não é aparelho

    page = LexborHTMLParser(client.get("/devices").text)

    cards = page.css(".device-card")
    assert [c.css_first("h3").text().strip() for c in cards] == ["iPhone do Felipe", "Android"]
    for card in cards:
        assert card.css_first("button").text().strip() == "Remover"
        assert "Conectado em" in card.text()


def test_devices_page_without_phones_points_to_the_phone_page(client, service):
    page = client.get("/devices")

    assert page.status_code == 200
    assert "Nenhum aparelho conectado" in page.text
    assert 'href="/mobile"' in page.text


def test_devices_page_is_highlighted_in_the_menu(client, service):
    page = LexborHTMLParser(client.get("/devices").text)

    assert page.css_first('.sidenav a[aria-current="page"]').attributes["href"] == "/devices"


def test_phone_page_links_to_the_devices_list(client, service, session):
    _pair_phone(session)

    page = LexborHTMLParser(client.get("/mobile").text)

    link = page.css_first('main a[href="/devices"]')
    assert "1" in link.text()


def test_removing_a_phone_forgets_it_and_updates_sync(client, service, session):
    device = _pair_phone(session)

    response = client.post(f"/mobile/devices/{device.id}/delete", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/devices?msg=device_removed"
    assert devices.paired(session) == []
    assert service.refreshed == 1


def test_removing_unknown_phone_is_404(client, service):
    assert client.post("/mobile/devices/999/delete").status_code == 404


def test_page_shows_relay_status(client, service, session):
    _pair_phone(session)
    service.running = True

    page = client.get("/devices")

    assert "3 de 4" in page.text


def test_selftest_checks_everything_the_installed_app_needs(client, service):
    response = client.get("/mobile/selftest")

    assert response.status_code == 200
    report = response.json()
    assert report["ok"] is True
    assert set(report["checks"]) == {"crypto", "qrcode", "push", "webrtc"}
    assert all(v == "ok" for v in report["checks"].values())


def test_selftest_reports_what_failed(client, service, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("faltou a biblioteca")

    monkeypatch.setattr(crypto, "sign_event", broken)

    report = client.get("/mobile/selftest").json()

    assert report["ok"] is False
    assert "faltou a biblioteca" in report["checks"]["crypto"]


def test_app_start_turns_sync_on_only_with_paired_phones(engine, session, service, monkeypatch):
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
    monkeypatch.setattr(settings, "mobile_app_url", "https://exemplo.github.io/app/")

    text = client.post("/mobile/pair").text

    assert "https://exemplo.github.io/app/#p=" in text
    assert _link_data(text)["pc"] == devices.identity(session).keys.public


def test_link_to_devices_refreshes_after_pairing(client, service, session):
    _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get("/mobile").text)
    section = page.css_first("[hx-trigger='mobile-devices-changed from:body']")

    assert section.attributes["hx-select"] == f"#{section.attributes['id']}"
    assert section.css_first('a[href="/devices"]') is not None


def test_pairing_done_offers_the_devices_list(client, service, session):
    device = _pair_phone(session, "iPhone")

    page = client.get(f"/mobile/pair/{device.id}")

    assert 'href="/devices"' in page.text


def test_remove_button_reloads_the_devices_page(client, service, session):
    device = _pair_phone(session)

    response = client.post(f"/mobile/devices/{device.id}/delete", headers={"HX-Request": "true"})

    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/devices?msg=device_removed"


def test_devices_page_has_an_add_button_that_shows_the_pairing_qr_code(client, service):
    page = LexborHTMLParser(client.get("/devices").text)

    button = page.css_first("#pairing button")
    assert "Adicionar aparelho" in button.text()
    assert button.attributes["hx-post"] == "/mobile/pair"
    assert button.attributes["hx-target"] == "#pairing"


def test_cards_refresh_when_a_phone_is_added_from_the_devices_page(client, service, session):
    _pair_phone(session, "iPhone")

    page = LexborHTMLParser(client.get("/devices").text)
    section = page.css_first("[hx-trigger='mobile-devices-changed from:body']")

    assert section.attributes["hx-get"] == "/devices"
    assert section.attributes["hx-select"] == f"#{section.attributes['id']}"
    assert section.css_first(".device-card h3").text().strip() == "iPhone"
