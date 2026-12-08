"""Cadastro de produto a partir de um link.

O "Monitorar" da tela Produtos e o "Adicionar produto" do celular (app/mobile/sync.py)
passam por aqui.

No PC são dois passos (prévia na tela, depois salvar). Do celular é um só: add_from_link
lê a página, confere o que a tela do PC conferiria e salva, ou devolve o motivo para o
celular mostrar. A busca nas outras lojas fica reservada; quem chamou roda
discovery.run_reserved.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal

import httpx
from sqlmodel import Session, col, select

from app.models import (
    Condition,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductStatus,
    Store,
    utcnow,
)
from app.services import discovery, products
from app.services.preview import PreviewResult, preview
from app.sources import canonical_url, ensure_store
from app.sources.base import PageReadingBlocked, ParseError, ProductData
from app.sources.fetcher import BlockedError, FetchError, InvalidUrlError, validate_url

log = logging.getLogger(__name__)

FULL = (
    "Você já monitora o máximo de produtos. Pause um para abrir vaga ou adicione outra chave "
    "da SerpApi."
)
NO_PRICE = "Achei o produto, mas a página não mostra o preço."


def read_link(session: Session, url: str) -> tuple[PreviewResult | None, str | None]:
    """Lê a página do link colado, transformando falhas em mensagem para a tela.

    Args:
        session: Sessão do banco.
        url: Link colado.

    Returns:
        (prévia, None) se deu certo, ou (None, mensagem de erro).
    """
    try:
        return preview(session, url), None
    except InvalidUrlError as exc:
        return None, f"Link inválido: {exc}"
    except BlockedError:
        return None, "A loja bloqueou a leitura desta página. Tente de novo em alguns minutos."
    except (FetchError, httpx.HTTPError) as exc:
        return None, f"Não deu para abrir a página: {exc}"
    except (ParseError, PageReadingBlocked) as exc:
        return None, str(exc)
    except Exception as exc:  # link fora do esperado: mensagem na tela, não erro 500
        log.exception("Falha ao ler o link %s", url)
        return None, f"Não deu para ler este link: {exc}"


def page_opened(session: Session, store: Store, price_from_search: bool) -> None:
    """Passa a ler direto a loja que entrou pela busca, porque a página do link abriu com preço.

    Daí em diante, o monitor de 6h pega o preço das ofertas dela na página.

    Args:
        session: Sessão do banco.
        store: Loja do link.
        price_from_search: Se o preço da prévia veio da busca (a página não abriu).
    """
    if not price_from_search and store.adapter == "google_shopping":
        log.info("A página de %s abriu: a loja passa a ser lida direto", store.domain)
        store.adapter = "generic_jsonld"
        session.add(store)


def add_confirmed_offer(
    session: Session,
    product: Product,
    store: Store,
    url: str,
    title: str,
    price_cash: Decimal | None,
    price_card: Decimal | None = None,
    in_stock: bool = True,
    condition: str = "new",
    seller_name: str | None = None,
) -> None:
    """Salva a oferta do link que o próprio usuário colou, sem comparar.

    É o mesmo produto por definição, então entra como confirmada. Com preço, já grava a
    primeira leitura no histórico.

    Args:
        session: Sessão do banco.
        product: Produto da oferta.
        store: Loja da oferta.
        url: Link da oferta.
        title: Nome do anúncio.
        price_cash: Preço à vista; None se a página não mostra.
        price_card: Preço parcelado, se diferente.
        in_stock: Se está disponível.
        condition: Estado do produto; valor desconhecido vira "new".
        seller_name: Nome do vendedor.
    """
    snapshot = (
        PriceSnapshot(price_cash=price_cash, price_card=price_card, in_stock=in_stock)
        if price_cash
        else None
    )
    offer = Offer(
        product_id=product.id,
        store_id=store.id,
        url=url,
        title=title[:500],
        seller_name=seller_name or None,
        condition=condition if condition in Condition.__members__ else Condition.new,
        match_status=MatchStatus.confirmed,
        match_score=1.0,
        last_price=snapshot.price if snapshot else None,
        last_checked_at=utcnow() if snapshot else None,
    )
    session.add(offer)
    session.flush()
    if snapshot:
        snapshot.offer_id = offer.id
        session.add(snapshot)


def create(
    session: Session, data: ProductData, price_from_search: bool = False
) -> tuple[Product, Store]:
    """Salva o produto e reserva a busca nas outras lojas.

    A oferta do link entra junto, se a loja não estiver bloqueada.

    Args:
        session: Sessão do banco.
        data: Dados lidos do link.
        price_from_search: A loja bloqueia leitura e o preço virá da busca do Google.

    Returns:
        (produto, loja do link).
    """
    url = canonical_url(data.url)  # sem rastreio: a descoberta não duplica a oferta de origem
    product = Product(
        title=data.title.strip()[:500],
        brand=(data.brand or "").strip() or None,
        model=(data.model or "").strip() or None,
        gtin=(data.gtin or "").strip() or None,
        image_url=(data.image_url or "").strip() or None,
        source_url=url,
    )
    session.add(product)
    session.flush()
    # Site que bloqueia leitura: preço pela busca do Google; senão a página é lida.
    adapter = "google_shopping" if price_from_search else "generic_jsonld"
    store = ensure_store(session, url, adapter=adapter)
    page_opened(session, store, price_from_search)
    if store.enabled:
        add_confirmed_offer(
            session, product, store, url, product.title, data.price_cash, data.price_card,
            data.in_stock, data.condition, (data.seller_name or "").strip(),
        )  # fmt: skip
    session.commit()
    discovery.reserve(product.id)
    return product, store


@dataclass
class Added:
    """Resultado do "Adicionar produto" do celular.

    Attributes:
        ok: Se o produto está na lista (novo ou já existente).
        product_id: Id do produto.
        title: Nome do produto.
        error: Motivo de não ter dado certo.
        needs_title: A loja não mostra o nome: o celular pede para digitar.
        already: O link já estava na lista: nada novo foi salvo.
    """

    ok: bool
    product_id: int | None = None
    title: str | None = None
    error: str | None = None
    needs_title: bool = False
    already: bool = False  # o link já estava na lista: nada novo foi salvo

    def message(self) -> dict:
        """Resposta enviada ao celular.

        Returns:
            Os campos do resultado, com `product_id` como "id".
        """
        return {
            "ok": self.ok, "id": self.product_id, "title": self.title, "error": self.error,
            "needs_title": self.needs_title, "already": self.already,
        }  # fmt: skip


def _existing(session: Session, url: str) -> Product | None:
    """Produto fora da lixeira já cadastrado com esse link.

    Args:
        session: Sessão do banco.
        url: Link (comparado na forma canônica).

    Returns:
        O produto, ou None.
    """
    return session.exec(
        select(Product).where(
            Product.source_url == canonical_url(url),
            col(Product.status) != ProductStatus.trashed,
        )
    ).first()


def add_from_link(session: Session, url: str, title: str | None = None) -> Added:
    """O "Adicionar produto" do celular: lê o link e salva, ou diz por que não deu.

    Args:
        session: Sessão do banco.
        url: Link enviado pelo celular.
        title: Nome digitado no celular, quando a loja não mostra o nome.

    Returns:
        O resultado, com o produto salvo (ou já existente) ou a mensagem de erro.
    """
    url = (url or "").strip()
    try:
        validate_url(url)
    except InvalidUrlError as exc:
        return Added(ok=False, error=f"Link inválido: {exc}")
    found = _existing(session, url)
    if found is not None:
        return Added(ok=True, product_id=found.id, title=found.title, already=True)
    result, error = read_link(session, url)
    if result is None:
        return Added(ok=False, error=error)
    data = result.data
    found = _existing(session, data.url)  # link curto (meli.la) que leva a um já cadastrado
    if found is not None:
        return Added(ok=True, product_id=found.id, title=found.title, already=True)
    name = (title or "").strip() or data.title.strip()
    if not name:
        return Added(ok=False, needs_title=True, error="Esta loja não mostra o nome: digite.")
    if data.price_cash is None and not result.price_from_search:
        return Added(ok=False, error=NO_PRICE)
    if products.monitoring_count(session) >= products.max_monitoring(session):
        return Added(ok=False, error=FULL)
    data.title = name
    product, _ = create(session, data, result.price_from_search)
    log.info("Produto adicionado pelo celular: %s", product.title)
    return Added(ok=True, product_id=product.id, title=product.title)
