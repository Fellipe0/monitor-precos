from datetime import timedelta
from decimal import Decimal

from app.models import MatchStatus, utcnow
from app.services.pricing import compute_reference, remove_outliers, update_reference
from helpers import make_offer, make_product, snapshot


def test_median_of_current_prices(session):
    product = make_product(session)
    for slug, price in [("kabum", "1000"), ("magalu", "1100"), ("amazon", "1300")]:
        make_offer(session, product, slug, price)
    assert compute_reference(session, product.id) == Decimal("1100.00")


def test_extreme_outlier_is_ignored():
    prices = [Decimal(p) for p in ("9.90", "990", "1000", "1020")]
    assert remove_outliers(prices) == [Decimal("990"), Decimal("1000"), Decimal("1020")]


def test_outlier_does_not_pull_reference(session):
    product = make_product(session)
    for slug, price in [
        ("kabum", "990"), ("magalu", "1000"), ("amazon", "1020"), ("casasbahia", "9.90"),
    ]:  # fmt: skip
        make_offer(session, product, slug, price)
    assert compute_reference(session, product.id) == Decimal("1000.00")


def test_ignores_out_of_stock_rejected_pending_and_stale(session):
    product = make_product(session)
    make_offer(session, product, "kabum", "1000")
    make_offer(session, product, "magalu", "1100")
    make_offer(session, product, "amazon", "1200")
    make_offer(session, product, "casasbahia", "10", in_stock=False)
    make_offer(session, product, "kabum", "20", status=MatchStatus.rejected)
    make_offer(session, product, "magalu", "30", status=MatchStatus.pending)
    old = utcnow() - timedelta(days=40)
    make_offer(session, product, "amazon", "40", checked_at=old)
    assert compute_reference(session, product.id) == Decimal("1100.00")


def test_falls_back_to_30_day_history_with_few_offers(session):
    product = make_product(session)
    offer = make_offer(session, product, "kabum", "1000")
    for days, price in [(3, "1200"), (10, "1100"), (45, "5000")]:  # 45 dias fica de fora
        snapshot(session, offer, price, at=utcnow() - timedelta(days=days))
    assert compute_reference(session, product.id) == Decimal("1100.00")


def test_no_data_means_no_reference(session):
    product = make_product(session)
    assert compute_reference(session, product.id) is None
    assert update_reference(session, product.id) is None
    assert product.reference_updated_at is not None
