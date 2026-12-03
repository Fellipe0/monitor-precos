"""Interface comum das fontes: dados de produto, candidatos de busca e o contrato de adapter."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


class ParseError(Exception):
    """A página não tem dados de produto que dê para usar."""


class SourceDisabled(Exception):
    """Fonte sem credenciais configuradas."""


class PageReadingBlocked(Exception):
    """A loja bloqueia leitura automática; o app não abre a página dela."""


@dataclass
class ProductData:
    title: str
    url: str
    store_domain: str
    brand: str | None = None
    model: str | None = None
    gtin: str | None = None
    image_url: str | None = None
    price_cash: Decimal | None = None  # à vista (o menor preço da página)
    price_card: Decimal | None = None  # parcelado/cartão, quando a página mostra outro preço
    in_stock: bool = True
    condition: str = "new"
    seller_name: str | None = None


@dataclass
class Candidate:
    """Resultado de busca numa fonte: o mesmo produto, talvez, em alguma loja."""

    title: str
    price: Decimal | None  # o preço anunciado (à vista)
    store_domain: str
    url: str
    price_card: Decimal | None = None  # total pagando parcelado, quando a busca informa
    # Faixa "O preço normalmente é de X–Y" do Google para o produto achado.
    typical_prices: tuple[Decimal, Decimal] | None = None
    thumbnail: str | None = None
    source: str = ""
    condition: str = "new"
    seller_name: str | None = None
    gtin: str | None = None
    brand: str | None = None
    model: str | None = None


class Adapter(Protocol):
    """Lê o HTML de uma página de produto. Um adapter pode ter também `fetch(url)`, que busca
    os dados por API e devolve None quando não consegue (aí a página é lida)."""

    def parse(self, html: str, url: str) -> ProductData: ...
