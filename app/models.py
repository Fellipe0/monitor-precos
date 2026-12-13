"""Tabelas do SQLite (SQLModel). Dinheiro sempre em Decimal, guardado como texto exato."""

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Index, String, UniqueConstraint
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel

from app.config import settings


def utcnow() -> datetime:
    """Agora em UTC, com fuso (o UTCDateTime do SQLModel recusa datas sem fuso).

    Returns:
        O momento atual em UTC.
    """
    return datetime.now(UTC)


class DecimalText(TypeDecorator):
    """Tipo de coluna que guarda Decimal como texto exato.

    O SQLite guardaria Numeric como float e perderia centavos; texto mantém o valor exato.
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """Converte o valor em texto ao gravar.

        Args:
            value: Valor a gravar.
            dialect: Dialeto do banco (não usado).

        Returns:
            O valor em texto, ou None.
        """
        return None if value is None else str(Decimal(value))

    def process_result_value(self, value, dialect):
        """Converte o texto em Decimal ao ler.

        Args:
            value: Texto lido do banco.
            dialect: Dialeto do banco (não usado).

        Returns:
            O valor em Decimal, ou None.
        """
        return None if value is None else Decimal(value)


class ProductStatus(StrEnum):
    """Situação do produto na lista.

    Attributes:
        monitoring: Sendo monitorado.
        paused: Fora do monitoramento, mas na lista.
        purchased: Marcado como comprado.
        trashed: Na lixeira; apagado de vez depois de 30 dias.
    """

    monitoring = "monitoring"
    paused = "paused"  # fora do monitoramento, mas na lista
    purchased = "purchased"
    trashed = "trashed"  # na lixeira: apagado de vez depois de 30 dias


class Condition(StrEnum):
    """Estado do produto anunciado.

    Attributes:
        new: Novo.
        used: Usado.
        refurbished: Recondicionado.
    """

    new = "new"
    used = "used"
    refurbished = "refurbished"


class MatchStatus(StrEnum):
    """Resultado da comparação entre a oferta e o produto.

    Attributes:
        auto: Parecida o bastante: entrou sozinha.
        pending: Duvidosa: espera a pessoa aprovar ou rejeitar.
        confirmed: A pessoa confirmou (ou é o link que ela colou).
        rejected: Não é o mesmo produto.
    """

    auto = "auto"
    pending = "pending"
    confirmed = "confirmed"
    rejected = "rejected"


VALID_MATCH = (MatchStatus.auto, MatchStatus.confirmed)


class Store(SQLModel, table=True):
    """Loja conhecida pelo app.

    Attributes:
        id: Chave primária.
        slug: Identificador único.
        name: Nome mostrado na tela.
        domain: Domínio do site.
        enabled: False quando a pessoa bloqueou a loja.
        adapter: Leitor da loja (módulo de app.sources).
    """

    __tablename__ = "stores"

    id: int | None = Field(default=None, primary_key=True)
    slug: str = Field(unique=True, index=True)
    name: str
    domain: str
    enabled: bool = True
    adapter: str = "generic_jsonld"


class Product(SQLModel, table=True):
    """Produto monitorado.

    Attributes:
        id: Chave primária.
        title: Nome do produto.
        brand: Marca.
        model: Modelo.
        gtin: Código de barras.
        image_url: Link da imagem.
        source_url: Link colado ao cadastrar (canônico).
        status: Situação na lista.
        reference_price: Valor médio de todos os preços achados; o alerta compara com ele.
        reference_updated_at: Quando o valor médio foi recalculado.
        typical_price_low: Início da faixa "O preço normalmente é de X–Y" do Google.
        typical_price_high: Fim dessa faixa.
        alert_threshold_pct: Quanto abaixo do valor médio (%) o preço precisa ficar.
        created_at: Quando foi cadastrado.
        purchased_at: Quando foi marcado como comprado.
        trashed_at: Quando foi para a lixeira.
        search_removed: Termos tirados da busca, um por linha (minúsculas, sem acento).
        allow_packs: Se a busca também traz ofertas em pack/kit.
    """

    __tablename__ = "products"

    id: int | None = Field(default=None, primary_key=True)
    title: str
    brand: str | None = None
    model: str | None = None
    gtin: str | None = None
    image_url: str | None = None
    source_url: str
    status: ProductStatus = ProductStatus.monitoring
    # Valor médio de todos os preços achados (app/services/pricing.py); o alerta compara com ele.
    reference_price: Decimal | None = Field(default=None, sa_type=DecimalText)
    reference_updated_at: datetime | None = None
    # Faixa "O preço normalmente é de X–Y" do Google: é o ponto de partida do valor médio.
    typical_price_low: Decimal | None = Field(default=None, sa_type=DecimalText)
    typical_price_high: Decimal | None = Field(default=None, sa_type=DecimalText)
    alert_threshold_pct: Decimal = Field(
        default_factory=lambda: settings.default_alert_threshold_pct, sa_type=DecimalText
    )
    created_at: datetime = Field(default_factory=utcnow)
    purchased_at: datetime | None = None
    trashed_at: datetime | None = None
    # Termos que a pessoa tirou da busca na página do produto, um por linha (minúsculas, sem
    # acento). A busca é sempre a automática pelos links, sem esses termos.
    search_removed: str | None = None
    # Marcado: a busca também traz ofertas em pack/kit. Desmarcado (o padrão do produto novo):
    # só traz anúncio de 1 unidade; o pack já salvo continua sendo monitorado. Pack sempre conta
    # pelo preço por unidade. O "1" do banco é da migração 0009: os produtos que já existiam
    # continuaram aceitando packs.
    allow_packs: bool = Field(default=False, sa_column_kwargs={"server_default": "1"})


class ProductLink(SQLModel, table=True):
    """Outro link do mesmo produto (outra loja, site do fabricante).

    O nome que a página dele mostra vira mais uma busca e mais um nome para comparar as
    ofertas.

    Attributes:
        id: Chave primária.
        product_id: Produto do link.
        url: Link.
        title: Nome que a página mostra.
        brand: Marca.
        model: Modelo.
        gtin: Código de barras.
        created_at: Quando o link foi adicionado.
    """

    __tablename__ = "product_links"
    __table_args__ = (UniqueConstraint("product_id", "url", name="uq_product_links_product_url"),)

    id: int | None = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="products.id", index=True)
    url: str
    title: str
    brand: str | None = None
    model: str | None = None
    gtin: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Offer(SQLModel, table=True):
    """O produto à venda numa loja.

    Attributes:
        id: Chave primária.
        product_id: Produto.
        store_id: Loja.
        url: Link do anúncio.
        title: Nome do anúncio.
        seller_name: Vendedor, em marketplaces.
        condition: Estado do produto.
        match_status: Resultado da comparação com o produto.
        match_score: Nota da comparação (0 a 1).
        is_active: False depois de 5 falhas seguidas de leitura.
        last_price: Último preço que conta (PriceSnapshot.price).
        last_checked_at: Quando o preço foi lido pela última vez.
        last_error: Erro da última leitura que falhou.
        consecutive_failures: Falhas seguidas de leitura.
        price_source: De onde veio o preço: "page" (página da loja) ou a fonte da busca
            ("serpapi", "mercadolivre"), quando a loja bloqueia leitura automática.
    """

    __tablename__ = "offers"
    __table_args__ = (UniqueConstraint("product_id", "url", name="uq_offers_product_url"),)

    id: int | None = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="products.id", index=True)
    store_id: int = Field(foreign_key="stores.id")
    url: str
    title: str
    seller_name: str | None = None
    condition: Condition = Condition.new
    match_status: MatchStatus = MatchStatus.pending
    match_score: float = 0.0
    is_active: bool = True
    last_price: Decimal | None = Field(default=None, sa_type=DecimalText)
    last_checked_at: datetime | None = None
    last_error: str | None = None
    # Falhas seguidas; com 5 a oferta é desativada.
    consecutive_failures: int = 0
    # last_price é o preço que conta (PriceSnapshot.price). De onde ele veio: "page" (página
    # da loja) ou a fonte da busca ("serpapi" = Google Shopping, "mercadolivre"), usada quando
    # a loja bloqueia leitura automática.
    price_source: str = Field(default="page", sa_column_kwargs={"server_default": "page"})


class PriceSnapshot(SQLModel, table=True):
    """Uma leitura de preço de uma oferta.

    Attributes:
        id: Chave primária.
        offer_id: Oferta lida.
        price_cash: Preço à vista.
        price_card: Preço parcelado, se a loja mostra outro.
        in_stock: Se estava disponível.
        captured_at: Quando foi lido.
    """

    __tablename__ = "price_snapshots"
    __table_args__ = (Index("ix_price_snapshots_offer_captured", "offer_id", "captured_at"),)

    id: int | None = Field(default=None, primary_key=True)
    offer_id: int = Field(foreign_key="offers.id")
    price_cash: Decimal = Field(sa_type=DecimalText)
    price_card: Decimal | None = Field(default=None, sa_type=DecimalText)
    in_stock: bool = True
    captured_at: datetime = Field(default_factory=utcnow)

    @property
    def price(self) -> Decimal:
        """O preço que conta: pagando parcelado, sem o desconto à vista (Pix/boleto).

        Loja que mostra um preço só: esse preço.
        """
        return self.price_card if self.price_card is not None else self.price_cash


class Alert(SQLModel, table=True):
    """Alerta de preço baixo enviado.

    Attributes:
        id: Chave primária.
        product_id: Produto.
        offer_id: Oferta que ficou barata.
        price: Preço por unidade que disparou o alerta.
        reference_price: Valor médio na hora do alerta.
        sent_at: Quando foi enviado.
    """

    __tablename__ = "alerts"

    id: int | None = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="products.id", index=True)
    offer_id: int = Field(foreign_key="offers.id")
    price: Decimal = Field(sa_type=DecimalText)
    reference_price: Decimal = Field(sa_type=DecimalText)
    sent_at: datetime = Field(default_factory=utcnow)


class ApiUsage(SQLModel, table=True):
    """Buscas gastas por mês em cada chave de API.

    Attributes:
        id: Chave primária.
        provider: "serpapi:<id da chave>": uma contagem por chave da SerpApi.
        year_month: Mês da contagem ("2026-11").
        count: Buscas gastas no mês.
    """

    __tablename__ = "api_usage"
    __table_args__ = (
        UniqueConstraint("provider", "year_month", name="uq_api_usage_provider_month"),
    )

    id: int | None = Field(default=None, primary_key=True)
    provider: str  # "serpapi:<id da chave>": uma contagem por chave da SerpApi
    year_month: str  # "2026-11"
    count: int = 0


class SerpApiKey(SQLModel, table=True):
    """Chave da SerpApi.

    A busca usa a primeira até acabar a cota do mês e passa para a próxima.

    Attributes:
        id: Chave primária (também a ordem de uso).
        key: A chave.
        created_at: Quando foi cadastrada.
    """

    __tablename__ = "serpapi_keys"

    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(unique=True)
    created_at: datetime = Field(default_factory=utcnow)


class MobileIdentity(SQLModel, table=True):
    """Chaves do PC para o app de celular (uma linha só).

    A identidade Nostr assina tudo o que o PC publica, e a chave VAPID assina as
    notificações enviadas ao celular.

    Attributes:
        id: Chave primária.
        nostr_secret: Chave privada Nostr, em hex.
        vapid_private: Chave privada VAPID, em PEM.
        created_at: Quando foi criada.
    """

    __tablename__ = "mobile_identity"

    id: int | None = Field(default=None, primary_key=True)
    nostr_secret: str  # hex
    vapid_private: str  # PEM
    created_at: datetime = Field(default_factory=utcnow)


class MobileDevice(SQLModel, table=True):
    """Aparelho pareado pelo QR code ou pelo código de conexão.

    Também guarda um código ainda esperando leitura (pubkey vazia). Celular só vê a
    lista e adiciona; outro PC usa o app inteiro.

    `secret` é a chave do aparelho (AES-256, base64url) que vai no QR code: cifra tudo o
    que o PC e esse celular trocam. Remover o aparelho apaga a chave, e o PC para de falar
    com ele.

    Attributes:
        id: Chave primária.
        name: Nome que o aparelho manda (o modelo ou o nome do PC); muda a cada "olá".
        nickname: Apelido dado no PC; quando existe, é o nome que aparece na tela.
        kind: "phone" (o app do celular) ou "pc" (outro PC usando este).
        secret: Chave do aparelho.
        pubkey: Chave pública Nostr do celular; vazia enquanto espera a leitura.
        push_subscription: JSON do PushSubscription do navegador.
        created_at: Quando o pareamento começou.
        expires_at: QR code sem leitura até aqui é descartado.
        paired_at: Quando o celular leu o QR code.
        last_seen_at: Último contato do celular.
    """

    __tablename__ = "mobile_devices"

    id: int | None = Field(default=None, primary_key=True)
    name: str = "Celular"
    nickname: str | None = None
    kind: str = "phone"  # "phone" (o app do celular) ou "pc" (outro PC usando este)
    secret: str = Field(unique=True)
    pubkey: str | None = Field(default=None, index=True)
    push_subscription: str | None = None  # JSON do PushSubscription do navegador
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime | None = None  # QR code sem leitura até aqui é descartado
    paired_at: datetime | None = None
    last_seen_at: datetime | None = None


class TelegramChannel(SQLModel, table=True):
    """Canal público do Telegram onde o app procura promoções dos produtos monitorados.

    O app lê a prévia pública do canal (t.me/s/<nome>) e só olha as mensagens que chegaram
    depois do cadastro: `last_message_id` é a última já lida.

    Attributes:
        id: Chave primária.
        name: Nome do canal, sem @ e em minúsculas.
        title: Nome que o canal mostra.
        last_message_id: Número da última mensagem lida; as novas vêm depois dele.
        last_checked_at: Quando o canal foi lido pela última vez.
        last_error: Erro da última leitura que falhou.
        offers_found: Quantas ofertas as mensagens do canal já trouxeram.
        created_at: Quando o canal foi cadastrado.
    """

    __tablename__ = "telegram_channels"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    title: str
    last_message_id: int = 0
    last_checked_at: datetime | None = None
    last_error: str | None = None
    offers_found: int = 0
    created_at: datetime = Field(default_factory=utcnow)
