"""Lista de produtos: menor preço de cada um, desvio do valor médio e a ordem da tela.

Usada pela tela Produtos e pela lista que vai para o app de celular.
"""

from decimal import Decimal

from sqlmodel import Session, col, func, select

from app.models import VALID_MATCH, MatchStatus, Offer, Product, ProductStatus, Store
from app.services import discovery, pricing, products


def deviation(price: Decimal | None, reference: Decimal | None) -> Decimal | None:
    """Quanto o preço está acima (+) ou abaixo (−) do valor médio, em %.

    Args:
        price: Preço da oferta.
        reference: Valor médio do produto.

    Returns:
        A diferença em % com uma casa decimal, ou None sem preço ou sem valor médio.
    """
    if price is None or not reference:
        return None
    return ((price / reference - 1) * 100).quantize(Decimal("0.1"))


def card(session: Session, product: Product, stores: dict[int, Store]) -> dict:
    """Monta o card de um produto para a lista.

    Considera só as ofertas ativas, válidas e com preço, de lojas liberadas; pack conta
    pelo preço por unidade.

    Args:
        session: Sessão do banco.
        product: Produto do card.
        stores: Lojas por id.

    Returns:
        Dicionário com o produto, a melhor oferta, o preço e a loja dela, o desvio do
        valor médio, o número de lojas, a última verificação, se há busca em andamento,
        os dias até sair da lixeira e quantas ofertas esperam confirmação.
    """
    offers = session.exec(
        select(Offer)
        .join(Store, col(Store.id) == Offer.store_id)
        .where(
            Offer.product_id == product.id,
            Offer.is_active,
            col(Offer.match_status).in_(VALID_MATCH),
            col(Offer.last_price).is_not(None),
            Store.enabled,
        )
    ).all()
    prices = {o.id: pricing.unit_price(o.title, o.last_price) for o in offers}
    best = min(offers, key=lambda o: prices[o.id], default=None)
    pending = session.exec(  # as mesmas da caixa "Confirme" da tela do produto
        select(func.count())
        .select_from(Offer)
        .join(Store, col(Store.id) == Offer.store_id)
        .where(
            Offer.product_id == product.id,
            Offer.match_status == MatchStatus.pending,
            Store.enabled,
        )
    ).one()
    return {
        "product": product,
        "best": best,
        "best_price": prices[best.id] if best else None,
        "best_store": stores[best.store_id].name if best else None,
        "deviation": deviation(prices[best.id] if best else None, product.reference_price),
        "stores": len({o.store_id for o in offers}),
        "last_checked": max((o.last_checked_at for o in offers if o.last_checked_at), default=None),
        "searching": discovery.is_running(product.id),
        "days_left": products.days_left(product),
        "pending": pending,
    }


def list_context(session: Session) -> dict:
    """Monta a lista de produtos da tela, fora os que estão na lixeira.

    Dentro de cada grupo, o maior desconto sobre o valor médio vem primeiro.

    Args:
        session: Sessão do banco.

    Returns:
        {"active": cards dos monitorados, "inactive": cards dos pausados e comprados}.
    """
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    rows = session.exec(
        select(Product)
        .where(Product.status != ProductStatus.trashed)
        .order_by(col(Product.id).desc())
    ).all()
    cards = [card(session, p, stores) for p in rows]
    # Dentro de cada grupo, o maior desconto sobre o valor médio primeiro.
    cards.sort(key=lambda c: c["deviation"] if c["deviation"] is not None else Decimal("1e9"))
    monitoring = [c for c in cards if c["product"].status == ProductStatus.monitoring]
    others = [c for c in cards if c["product"].status != ProductStatus.monitoring]
    return {"active": monitoring, "inactive": others}
