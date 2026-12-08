"""Testes da verificação periódica dos preços e da regra do alerta."""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlmodel import select

from app.models import Alert, MatchStatus, ProductStatus, Store, utcnow
from app.money import brl
from app.services import monitor
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from helpers import make_offer, make_product


class Page:
    """Substitui load_product: devolve o preço configurado, ou levanta erro."""

    def __init__(self, price="1000.00", in_stock=True, error=None, card=None):
        """Configura a página.

        Args:
            price: Preço à vista em texto.
            in_stock: Se está disponível.
            error: Exceção levantada ao ler, se houver.
            card: Preço parcelado em texto, se houver.
        """
        self.price, self.in_stock, self.error, self.calls = price, in_stock, error, 0
        self.card = card

    def __call__(self, url, adapter="generic_jsonld"):
        """Lê a página (substitui load_product).

        Args:
            url: Link da oferta.
            adapter: Leitor da loja (ignorado).

        Returns:
            Os dados do produto configurados.

        Raises:
            Exception: A exceção configurada em `error`.
        """
        self.calls += 1
        if self.error:
            raise self.error
        return ProductData(
            title="x", url=url, store_domain="kabum.com.br",
            price_cash=Decimal(self.price), in_stock=self.in_stock,
            price_card=Decimal(self.card) if self.card else None,
        )  # fmt: skip


@pytest.fixture
def notified():
    """Lista onde os alertas mostrados são registrados.

    Returns:
        Lista vazia.
    """
    return []


@pytest.fixture
def product(session):
    """Produto com valor médio de R$ 1.000.

    Args:
        session: Sessão do banco.

    Returns:
        O produto.
    """
    return make_product(session, reference_price=Decimal("1000.00"))


def run(session, product, notified):
    """Verifica o produto registrando os alertas.

    Args:
        session: Sessão do banco.
        product: Produto.
        notified: Lista onde os alertas são registrados.

    Returns:
        Quantos alertas dispararam.
    """
    return monitor.check_product(session, product.id, notify=lambda *a: notified.append(a))


def test_alert_fires_at_threshold(session, product, notified, monkeypatch):
    """O alerta dispara exatamente no gatilho (5% abaixo do valor médio)."""
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("950.00"))  # exatamente 5% abaixo
    assert run(session, product, notified) == 1
    title, store_name, price, reference, pct, url = notified[0]
    assert (store_name, price, reference, pct, url) == (
        "Kabum", Decimal("950.00"), Decimal("1000.00"), Decimal("5.0"), offer.url,
    )  # fmt: skip
    assert session.exec(select(Alert)).one().price == Decimal("950.00")
    assert offer.last_price == Decimal("950.00")


def test_cash_discount_alone_does_not_alert(session, product, notified, monkeypatch):
    """Desconto só à vista não dispara alerta."""
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("900.00", card="1000.00"))  # só no Pix
    assert run(session, product, notified) == 0
    assert offer.last_price == Decimal("1000.00")


def test_no_alert_above_threshold(session, product, notified, monkeypatch):
    """Preço acima do gatilho não dispara alerta."""
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("951.00"))
    assert run(session, product, notified) == 0


def test_no_alert_when_out_of_stock(session, product, notified, monkeypatch):
    """Sem estoque, não há alerta."""
    make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page("800.00", in_stock=False))
    assert run(session, product, notified) == 0


def test_no_repeat_within_24h_unless_price_drops(session, product, notified, monkeypatch):
    """Em 24 h a mesma oferta só alerta de novo se o preço cair mais."""
    # 10 dias a R$ 1.000: o valor médio continua perto disso depois das leituras de hoje
    make_offer(session, product, "kabum", "1000.00", checked_at=utcnow() - timedelta(days=10))
    monkeypatch.setattr(monitor, "load_product", Page("900.00"))
    assert run(session, product, notified) == 1
    assert run(session, product, notified) == 0  # mesmo preço, menos de 24h
    monkeypatch.setattr(monitor, "load_product", Page("880.00"))
    assert run(session, product, notified) == 1  # caiu mais


def test_repeats_after_24h(session, product, notified, monkeypatch):
    """Depois de 24 h a oferta pode alertar de novo."""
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
    """Produto comprado não é verificado."""
    make_offer(session, product, "kabum", "1000.00")
    product.status = ProductStatus.purchased
    session.commit()
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0
    assert page.calls == 0


def test_pending_offers_are_not_checked(session, product, notified, monkeypatch):
    """Ofertas pendentes não são verificadas."""
    make_offer(session, product, "kabum", "1000.00", status=MatchStatus.pending)
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0
    assert page.calls == 0


def test_offer_deactivated_after_five_failures(session, product, notified, monkeypatch):
    """A oferta é desativada depois de 5 falhas seguidas."""
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page(error=BlockedError("bloqueado")))
    for _ in range(4):
        run(session, product, notified)
    assert offer.is_active and offer.consecutive_failures == 4
    run(session, product, notified)
    assert not offer.is_active
    assert offer.last_error == "bloqueado"


def test_success_resets_failure_count(session, product, notified, monkeypatch):
    """Uma leitura bem-sucedida zera a contagem de falhas."""
    offer = make_offer(session, product, "kabum", "1000.00")
    monkeypatch.setattr(monitor, "load_product", Page(error=BlockedError("bloqueado")))
    run(session, product, notified)
    monkeypatch.setattr(monitor, "load_product", Page("1000.00"))
    run(session, product, notified)
    assert offer.consecutive_failures == 0 and offer.last_error is None


def test_check_all_isolates_errors(session, monkeypatch):
    """Erro num produto não para a verificação dos outros."""
    first = make_product(session, title="A")
    second = make_product(session, title="B")
    seen = []

    def flaky(s, product_id):
        """Verificação que quebra no primeiro produto.

        Args:
            s: Sessão do banco (ignorada).
            product_id: Id do produto.

        Raises:
            RuntimeError: Sempre.
        """
        seen.append(product_id)
        if product_id == first.id:
            raise RuntimeError("quebrou")

    monkeypatch.setattr(monitor, "check_product", flaky)
    monitor.check_all()
    assert seen == [first.id, second.id]


def test_blocked_store_is_skipped_without_counting_failures(
    session, product, notified, monkeypatch
):
    """Loja que bloqueia leitura é pulada sem contar falha."""
    offer = make_offer(session, product, "magalu", "1000.00", status=MatchStatus.confirmed)
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0
    assert page.calls == 0  # a página da Magalu nem é aberta
    assert offer.consecutive_failures == 0 and offer.is_active


def test_weekly_search_price_can_alert(session, product, notified, monkeypatch):
    """Preço vindo da busca semanal também pode alertar."""
    from app.services import discovery
    from app.sources.base import Candidate

    for slug in ("kabum", "amazon"):
        make_offer(session, product, slug, "1000.00", status=MatchStatus.confirmed)
    magalu = make_offer(
        session, product, "magalu", "1000.00", status=MatchStatus.confirmed,
        price_source="serpapi", url="https://www.magazineluiza.com.br/cooktop/p/1/",
    )  # fmt: skip
    found = Candidate(
        title=product.title, price=Decimal("900.00"), store_domain="magazineluiza.com.br",
        url=magalu.url, source="serpapi",
    )  # fmt: skip
    monkeypatch.setattr(discovery, "SOURCES", {"serpapi": lambda s, q, **_: [found]})
    sent = monitor.rediscover(session, product.id, notify=lambda *a: notified.append(a))
    assert sent == 1
    assert notified[0][1] == "Magalu" and notified[0][2] == Decimal("900.00")


def test_blocked_store_is_not_checked(session, product, notified, monkeypatch):
    """Loja bloqueada pela pessoa não é verificada."""
    offer = make_offer(session, product, "kabum", "1000.00")
    store_row = session.get(Store, offer.store_id)
    store_row.enabled = False
    session.commit()
    page = Page("100.00")
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 0 and page.calls == 0


def test_pack_alerts_by_unit_price_and_says_what_to_buy(session, product, notified, monkeypatch):
    """Pack alerta pelo preço por unidade e diz o que é preciso comprar."""
    product.allow_packs = True
    make_offer(session, product, "kabum", "3000.00", title=f"{product.title} Pack com 3")
    monkeypatch.setattr(monitor, "load_product", Page("2850.00"))  # 950 por unidade: 5% abaixo
    assert run(session, product, notified) == 1
    _, where, price, *_ = notified[0]
    assert price == Decimal("950.00")
    assert where == f"Kabum (pack com 3: {brl(Decimal('2850.00'))} no total)"
    assert session.exec(select(Alert)).one().price == Decimal("950.00")


def test_locked_product_keeps_checking_saved_packs(session, product, notified, monkeypatch):
    """Com a trava de pack, os packs já salvos continuam sendo verificados."""
    product.allow_packs = False  # só barra pack novo na busca
    session.commit()
    make_offer(session, product, "kabum", "3000.00", title=f"{product.title} Pack com 3")
    page = Page("1500.00")  # 500 por unidade
    monkeypatch.setattr(monitor, "load_product", page)
    assert run(session, product, notified) == 1 and page.calls == 1


def test_offer_that_no_longer_matches_does_not_alert(session, notified, monkeypatch):
    """Oferta que deixou de bater com o produto não alerta."""
    product = make_product(session, title="Lava Louças 14 Serviços Midea 220V",
                           reference_price=Decimal("1000.00"))  # fmt: skip
    offer = make_offer(session, product, "kabum", "1000.00",
                       title="Lava Louças 14 Serviços Midea 127V")  # fmt: skip
    monkeypatch.setattr(monitor, "load_product", Page("500.00"))
    assert run(session, product, notified) == 0  # a revisão recusa antes de ler o preço
    assert offer.match_status == MatchStatus.rejected
