"""Valor médio: média dos dias (cada dia = média das lojas), com a faixa do Google de partida."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.models import MatchStatus
from app.services import pricing
from app.services.pricing import compute_reference, remove_outliers, update_reference
from helpers import make_offer, make_product, snapshot

DAY0 = datetime(2026, 11, 1, 12, tzinfo=UTC)


def day(n: int, hour: int = 12) -> datetime:
    """Momento no dia N do teste.

    Args:
        n: Dias depois do dia inicial.
        hour: Hora do dia.

    Returns:
        O momento, em UTC.
    """
    return DAY0 + timedelta(days=n, hours=hour - 12)


def offer(session, product, slug, status=MatchStatus.auto):
    """Oferta sem preço, para o teste gravar as leituras.

    Args:
        session: Sessão do banco.
        product: Produto.
        slug: Loja.
        status: Resultado da comparação.

    Returns:
        A oferta salva.
    """
    return make_offer(session, product, slug, price=None, status=status)


def test_starts_from_google_range(session):
    """Sem preços, o valor médio é o meio da faixa do Google."""
    product = make_product(
        session, typical_price_low=Decimal("2564"), typical_price_high=Decimal("2799")
    )
    assert compute_reference(session, product.id) == Decimal("2681.50")


def test_google_range_counts_as_one_day(session):
    """A faixa do Google conta como um dia na média."""
    product = make_product(
        session, typical_price_low=Decimal("1000"), typical_price_high=Decimal("1200")
    )
    snapshot(session, offer(session, product, "kabum"), "900", at=day(0))
    snapshot(session, offer(session, product, "magalu"), "1100", at=day(0))
    # dia 0: (900 + 1100) / 2 = 1000; com o Google (1100): (1100 + 1000) / 2
    assert compute_reference(session, product.id, today=day(0).date()) == Decimal("1050.00")


def test_store_read_often_does_not_weigh_more(session):
    """Loja lida com frequência não pesa mais que as outras."""
    product = make_product(session)
    often = offer(session, product, "kabum")
    for n in range(3):
        for hour in (0, 6, 12, 18):
            snapshot(session, often, "1000", at=day(n, hour))
    snapshot(session, offer(session, product, "magalu"), "2000", at=day(0))  # vale até mudar
    assert compute_reference(session, product.id, today=day(2).date()) == Decimal("1500.00")


def test_last_price_of_the_day_counts(session):
    """Vale a última leitura do dia."""
    product = make_product(session)
    kabum = offer(session, product, "kabum")
    snapshot(session, kabum, "1000", at=day(0, 8))
    snapshot(session, kabum, "800", at=day(0, 20))
    snapshot(session, kabum, "1200", at=day(1))
    assert compute_reference(session, product.id, today=day(1).date()) == Decimal("1000.00")


def test_installment_price_counts_not_cash_discount(session):
    """Conta o preço parcelado, não o desconto à vista."""
    product = make_product(session)
    snapshot(session, offer(session, product, "kabum"), "900", card="1000", at=day(0))
    assert compute_reference(session, product.id, today=day(0).date()) == Decimal("1000.00")


def test_out_of_stock_leaves_the_average(session):
    """Loja sem estoque sai da média."""
    product = make_product(session)
    kabum, magalu = offer(session, product, "kabum"), offer(session, product, "magalu")
    snapshot(session, kabum, "1000", at=day(0))
    snapshot(session, magalu, "2000", at=day(0))
    snapshot(session, kabum, "1000", in_stock=False, at=day(1))
    assert compute_reference(session, product.id, today=day(1).date()) == Decimal("1750.00")


def test_extreme_outlier_is_ignored():
    """Preço absurdo sai da conta."""
    prices = [Decimal(p) for p in ("9.90", "990", "1000", "1020")]
    assert remove_outliers(prices) == [Decimal("990"), Decimal("1000"), Decimal("1020")]


def test_real_deal_is_not_an_outlier():
    """Uma oferta boa de verdade não é descartada."""
    prices = [Decimal(p) for p in ("1999", "2319", "2319", "2599")]
    assert remove_outliers(prices) == prices


def test_outlier_does_not_pull_the_day(session):
    """Preço absurdo não puxa a mediana do dia."""
    product = make_product(session)
    for slug, price in [
        ("kabum", "990"),
        ("magalu", "1000"),
        ("amazon", "1010"),
        ("casasbahia", "9.90"),
    ]:
        snapshot(session, offer(session, product, slug), price, at=day(0))
    assert compute_reference(session, product.id, today=day(0).date()) == Decimal("1000.00")


def test_ignores_rejected_and_pending_offers(session):
    """Ofertas rejeitadas e pendentes não entram no valor médio."""
    product = make_product(session)
    snapshot(session, offer(session, product, "kabum"), "1000", at=day(0))
    snapshot(session, offer(session, product, "magalu", MatchStatus.rejected), "20", at=day(0))
    snapshot(session, offer(session, product, "amazon", MatchStatus.pending), "30", at=day(0))
    assert compute_reference(session, product.id, today=day(0).date()) == Decimal("1000.00")


def test_no_data_means_no_reference(session):
    """Sem preço nem faixa do Google, não há valor médio."""
    product = make_product(session)
    assert compute_reference(session, product.id) is None
    assert update_reference(session, product.id) is None
    assert product.reference_updated_at is not None


def test_pack_counts_by_unit_price_locked_or_not(session):
    """Pack conta pelo preço por unidade, com a trava de pack ligada ou não."""
    product = make_product(session, title="Roteador Deco BE22", allow_packs=True)
    make_offer(session, product, "kabum", "1000.00")
    make_offer(session, product, "amazon", "2400.00", title="Roteador Deco BE22 Pack com 3")
    assert compute_reference(session, product.id) == Decimal("900.00")  # (1000 + 800) / 2
    product.allow_packs = False  # só barra pack novo na busca: o já salvo continua contando
    session.commit()
    assert compute_reference(session, product.id) == Decimal("900.00")
    assert len(pricing.valid_offers(session, product.id)) == 2


def test_product_sold_as_pack_is_also_compared_by_unit(session):
    """Produto vendido em pack também é comparado por unidade."""
    product = make_product(session, title="Roteador Deco BE22 Pack com 3", allow_packs=True)
    make_offer(session, product, "kabum", "2400.00")  # o próprio link de origem: pack de 3
    make_offer(session, product, "amazon", "1000.00", title="Roteador Deco BE22")
    assert compute_reference(session, product.id) == Decimal("900.00")  # (800 + 1000) / 2
    assert pricing.pack_note(product.title) == 3 and pricing.pack_note("Roteador Deco BE22") is None
    product.allow_packs = False  # o pack de origem continua contando
    session.commit()
    assert compute_reference(session, product.id) == Decimal("900.00")


def test_expensive_store_does_not_pull_the_day(session):
    """Loja cara demais não puxa o valor do dia."""
    product = make_product(session)
    for slug, price in [("kabum", "1000"), ("magalu", "1100"), ("amazon", "1900")]:
        snapshot(session, offer(session, product, slug), price, at=day(0))
    # mediana do dia; a média daria 1333,33 (1900 não passa do dobro: não é descartado)
    assert compute_reference(session, product.id, today=day(0).date()) == Decimal("1100.00")


def test_price_of_several_units_is_a_likely_kit():
    """Preço de 2 a 4 unidades das outras lojas é provável kit."""

    def ad(offer_id, price, title="Roteador Deco BE22"):
        """Anúncio mínimo para likely_kit.

        Args:
            offer_id: Id da oferta.
            price: Preço em texto.
            title: Nome do anúncio.

        Returns:
            Objeto com id, title e last_price.
        """
        return SimpleNamespace(id=offer_id, title=title, last_price=Decimal(price))

    prices = {1: Decimal("540"), 2: Decimal("530"), 3: Decimal("590"), 4: Decimal("1320.36")}
    assert pricing.likely_kit(ad(4, "1320.36"), prices) == 3  # 2,4× a mediana: kit mais barato
    assert pricing.likely_kit(ad(9, "600"), prices) is None
    assert pricing.likely_kit(ad(4, "1320.36", "Roteador Deco BE22 Pack com 3"), prices) is None
    assert pricing.likely_kit(ad(4, "1320.36"), {1: Decimal("540"), 4: Decimal("1")}) is None


def test_new_product_takes_only_single_units(session):
    """Produto novo começa aceitando só anúncio de 1 unidade."""
    assert make_product(session).allow_packs is False  # "Só unidade"
