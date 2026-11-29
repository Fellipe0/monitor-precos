from datetime import timedelta
from decimal import Decimal

import pytest
from sqlmodel import select

from app.models import Alert, MatchStatus, ProductStatus, utcnow
from app.services import monitor
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from helpers import make_offer, make_product


class Page:
    """Substitui load_product: devolve o preço configurado, ou levanta erro."""

    def __init__(self, price="1000.00", in_stock=True, error=None):
        self.price, self.in_stock, self.error, self.calls = price, in_stock, error, 0

    def __call__(self, url, adapter="generic_jsonld"):
        self.calls += 1
        if self.error:
            raise self.error
        return ProductData(
            title="x", url=url, store_domain="kabum.com.br",
            price_cash=Decimal(self.price), in_stock=self.in_stock,
        )  # fmt: skip


@pytest.fixture
def notified():
    return []


@pytest.fixture
def product(session):
    return make_product(session, reference_price=Decimal("1000.00"))


def run(session, product, notified):
    return monitor.check_product(session, product.id, notify=lambda *a: notified.append(a))


def test_alert_fires_at_threshold(session, product, notified, monkeypatch):
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("950.00"))  # exatamente 5% abaixo
    assert run(session, product, notified) == 1
    title, store_name, price, reference, pct, url = notified[0]
    assert (store_name, price, reference, pct, url) == (
        "Kabum", Decimal("950.00"), Decimal("1000.00"), Decimal("5.0"), offer.url,
    )  # fmt: skip
    assert session.exec(select(Alert)).one().price == Decimal("950.00")
    assert offer.last_price == Decimal("950.00")


def test_no_alert_above_threshold(session, product, notified, monkeypatch):
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("951.00"))
    assert run(session, product, notified) == 0


def test_no_alert_when_out_of_stock(session, product, notified, monkeypatch):
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("800.00", in_stock=False))
    assert run(session, product, notified) == 0


def test_no_repeat_within_24h_unless_price_drops(session, product, notified, monkeypatch):
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("900.00"))
    assert run(session, product, notified) == 1
    assert run(session, product, notified) == 0  # mesmo preço, menos de 24h
    monkeypatch.setattr(monitor, "load_product", Page("880.00"))
    assert run(session, product, notified) == 1  # caiu mais


def test_repeats_after_24h(session, product, notified, monkeypatch):
    offer = make_offer(session, product, "kabum", "1000.00")
    session.add(
        Alert(
            product_id=product.id, offer_id=offer.id, price=Decimal("900"),
            reference_price=Decimal("1000"), sent_at=utcnow() - timedelta(hours=25),
        )
    )  # fmt: skip
    session.commit()
    monkeypatch.setattr(monitor, "load_product", Page("900.00"))
    assert run(session, product, notified) == 1


def test_purchased_product_is_not_checked(session, product, notified, monkeypatch):
    make_offer(session, product, "kabum", "1000.00")
    product.status = ProductStatus.purchased
    session.commit()
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0
    assert page.calls == 0


def test_pending_offers_are_not_checked(session, product, notified, monkeypatch):
    make_offer(session, product, "kabum", "1000.00", status=MatchStatus.pending)
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0
    assert page.calls == 0


def test_offer_deactivated_after_five_failures(session, product, notified, monkeypatch):
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page(error=BlockedError("bloqueado")))
    for _ in range(4):
        run(session, product, notified)
    assert offer.is_active and offer.consecutive_failures == 4
    run(session, product, notified)
    assert not offer.is_active
    assert offer.last_error == "bloqueado"


def test_success_resets_failure_count(session, product, notified, monkeypatch):
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page(error=BlockedError("bloqueado")))
    run(session, product, notified)
    monkeypatch.setattr(monitor, "load_product", Page("1000.00"))
    run(session, product, notified)
    assert offer.consecutive_failures == 0 and offer.last_error is None


def test_check_all_isolates_errors(session, monkeypatch):
    first = make_product(session, title="A")
    second = make_product(session, title="B")
    seen = []

    def flaky(s, product_id):
        seen.append(product_id)
        if product_id == first.id:
            raise RuntimeError("quebrou")

    monkeypatch.setattr(monitor, "check_product", flaky)
    monitor.check_all()
    assert seen == [first.id, second.id]
