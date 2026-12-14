"""Tabelas do SQLite (SQLModel). Dinheiro sempre em Decimal, guardado como texto exato."""

from datetime import UTC, date, datetime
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


class MobileRequest(SQLModel, table=True):
    """Pedido que veio do celular (cadastro de produto ou voo) e a resposta que o PC deu.

    O celular guarda o que foi cadastrado com o PC desligado e manda de novo até receber a
    resposta, pela fila nos relays e pelo envio direto. Com a resposta guardada aqui, o mesmo
    pedido chegando de novo (outro relay, o PC reiniciado) não é cadastrado duas vezes.

    Attributes:
        id: Chave primária.
        device_id: Aparelho que pediu.
        req: Id do pedido, criado no celular.
        answer: JSON da resposta enviada ao celular.
        created_at: Quando o PC respondeu.
    """

    __tablename__ = "mobile_requests"
    __table_args__ = (UniqueConstraint("device_id", "req"),)

    id: int | None = Field(default=None, primary_key=True)
    device_id: int = Field(index=True)
    req: str
    answer: str
    created_at: datetime = Field(default_factory=utcnow)


class FlightStatus(StrEnum):
    """Situação do voo na lista.

    Attributes:
        monitoring: Checado todo dia; ocupa SLOTS_PER_FLIGHT vagas.
        paused: Fora do monitoramento, mas na lista.
        purchased: Marcado como comprado.
        ended: A data da ida passou; não é mais checado.
        trashed: Na lixeira; apagado de vez depois de 30 dias.
    """

    monitoring = "monitoring"
    paused = "paused"
    purchased = "purchased"
    ended = "ended"
    trashed = "trashed"


class Flight(SQLModel, table=True):
    """Voo monitorado: a rota nas datas, para as pessoas, pelo Google Voos.

    O preço que conta é o menor do dia, total da viagem para todas as pessoas (ida e volta,
    quando é ida e volta), como o Google Voos mostra.

    Attributes:
        id: Chave primária.
        origin: Códigos IATA de saída, separados por vírgula ("GRU,CGH").
        origin_name: Nome da cidade de saída.
        destination: Códigos IATA de chegada, separados por vírgula.
        destination_name: Nome da cidade de chegada.
        outbound_date: Dia da ida.
        return_date: Dia da volta; None quando é só ida.
        adults: Adultos (12 anos ou mais).
        children: Crianças (2 a 11 anos).
        infants: Bebês no colo (menos de 2 anos).
        nonstop: Só voo direto.
        status: Situação na lista.
        reference_price: Valor médio dos menores preços de cada dia; o alerta compara com ele.
        reference_updated_at: Quando o valor médio foi recalculado.
        typical_price_low: Início da faixa de preço normal do Google para a viagem.
        typical_price_high: Fim dessa faixa.
        price_level: O que o Google diz do preço de hoje: "low", "typical" ou "high".
        alert_threshold_pct: Quanto abaixo do valor médio (%) o preço precisa ficar.
        last_price: Menor preço da última checagem.
        last_checked_at: Quando foi checado pela última vez.
        last_error: Erro da última checagem que falhou.
        retry_at: Nova tentativa marcada depois de uma busca que veio vazia.
        google_flights_url: A busca no Google Voos, para o botão de abrir.
        created_at: Quando foi cadastrado.
        purchased_at: Quando foi marcado como comprado.
        trashed_at: Quando foi para a lixeira.
    """

    __tablename__ = "flights"

    id: int | None = Field(default=None, primary_key=True)
    origin: str
    origin_name: str
    destination: str
    destination_name: str
    outbound_date: date
    return_date: date | None = None
    adults: int = 1
    children: int = 0
    infants: int = 0
    nonstop: bool = False
    status: FlightStatus = FlightStatus.monitoring
    reference_price: Decimal | None = Field(default=None, sa_type=DecimalText)
    reference_updated_at: datetime | None = None
    typical_price_low: Decimal | None = Field(default=None, sa_type=DecimalText)
    typical_price_high: Decimal | None = Field(default=None, sa_type=DecimalText)
    price_level: str | None = None
    alert_threshold_pct: Decimal = Field(
        default_factory=lambda: settings.default_alert_threshold_pct, sa_type=DecimalText
    )
    last_price: Decimal | None = Field(default=None, sa_type=DecimalText)
    last_checked_at: datetime | None = None
    last_error: str | None = None
    retry_at: datetime | None = None
    google_flights_url: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    purchased_at: datetime | None = None
    trashed_at: datetime | None = None


class FlightQuote(SQLModel, table=True):
    """Uma checagem do voo: o menor preço e as melhores opções daquele momento.

    Attributes:
        id: Chave primária.
        flight_id: Voo checado.
        price: Menor preço, total da viagem.
        airline: Companhia da opção mais barata.
        summary: Resumo da opção mais barata ("TAP · direto").
        options: JSON com as melhores opções (companhia, voos, horários, escalas, preço).
        price_level: O que o Google disse do preço: "low", "typical" ou "high".
        captured_at: Quando foi checado.
    """

    __tablename__ = "flight_quotes"
    __table_args__ = (Index("ix_flight_quotes_flight_captured", "flight_id", "captured_at"),)

    id: int | None = Field(default=None, primary_key=True)
    flight_id: int = Field(foreign_key="flights.id")
    price: Decimal = Field(sa_type=DecimalText)
    airline: str
    summary: str
    options: str = "[]"
    price_level: str | None = None
    captured_at: datetime = Field(default_factory=utcnow)


class FlightAlert(SQLModel, table=True):
    """Alerta de voo barato enviado.

    Attributes:
        id: Chave primária.
        flight_id: Voo.
        price: Preço que disparou o alerta.
        reference_price: Valor médio na hora do alerta.
        summary: Opção que ficou barata ("TAP · direto").
        sent_at: Quando foi enviado.
    """

    __tablename__ = "flight_alerts"

    id: int | None = Field(default=None, primary_key=True)
    flight_id: int = Field(foreign_key="flights.id", index=True)
    price: Decimal = Field(sa_type=DecimalText)
    reference_price: Decimal = Field(sa_type=DecimalText)
    summary: str
    sent_at: datetime = Field(default_factory=utcnow)
