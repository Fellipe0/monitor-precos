"""Testes da prévia do link colado."""

import pytest

from app.services import preview as preview_module
from app.services.preview import preview
from app.sources.fetcher import FetchResult
from helpers import FIXTURES


@pytest.fixture(autouse=True)
def _no_redirect(monkeypatch):
    """Sem rede: o encurtador "não redireciona" (o endereço final é o próprio link).

    Args:
        monkeypatch: Fixture do pytest para trocar fetcher.resolve.
    """
    monkeypatch.setattr(preview_module.fetcher, "resolve", lambda url: url)


def test_short_link_uses_reader_of_destination_store(session, monkeypatch):
    """Link curto usa o leitor da loja de destino."""
    amazon = (FIXTURES / "html" / "real" / "amazon.com.br__1.html").read_text(encoding="utf-8")
    final = "https://www.amazon.com.br/dp/B082FQD17H?social_share=x"
    monkeypatch.setattr(
        preview_module.fetcher, "fetch", lambda url: FetchResult(amazon, final, 200, True)
    )
    result = preview(session, "https://a.co/d/0gesJhWp")
    assert result.store.slug == "amazon"
    assert result.data.title.startswith("Echo Dot")
    assert result.data.price_cash is not None
    assert result.data.url == final  # o produto é salvo com o endereço da loja, não o curto


def test_canonical_url_removes_tracking():
    """O link canônico tira os parâmetros de rastreio."""
    from app.sources import canonical_url

    a = "https://www.amazon.com.br/dp/B082FQD17H?lv=shuf&social_share=x"
    b = "https://www.amazon.com.br/Cooktop-Inducao/dp/b082fqd17h?source=ps-sl-shopping"
    assert canonical_url(a) == canonical_url(b) == "https://www.amazon.com.br/dp/B082FQD17H"
    assert (
        canonical_url("https://www.Kabum.com.br/produto/112948/mouse?utm_source=x#top")
        == "https://www.kabum.com.br/produto/112948/mouse"
    )


MAGALU_LINK = (
    "https://www.magazineluiza.com.br/cooktop-de-inducao-5-bocas-dako-select-painel-touch"
    "/p/dk40ahc5j6/ed/ck5b/?seller_id=ebomdecomprar&ads=patrocinado"
)


def test_blocked_store_name_comes_from_the_link(session, monkeypatch):
    """Em loja que bloqueia leitura, o nome vem do link e a página não é aberta."""

    def no_fetch(*args, **kwargs):
        """Falha se alguém tentar abrir a página.

        Args:
            *args: Ignorados.
            **kwargs: Ignorados.

        Raises:
            AssertionError: Sempre.
        """
        raise AssertionError("a página da Magalu não deve ser aberta")

    monkeypatch.setattr(preview_module.fetcher, "fetch", no_fetch)
    monkeypatch.setattr(preview_module, "load_product", no_fetch)
    result = preview_module.preview(session, MAGALU_LINK)
    assert result.price_from_search and result.store.slug == "magalu"
    assert result.data.title == "Cooktop de inducao 5 bocas dako select painel touch"
    assert result.data.url.endswith("/p/dk40ahc5j6/ed/ck5b/")  # sem o rastreio
    assert result.data.price_cash is None


def test_title_from_url():
    """O nome do produto sai das palavras do link."""
    from app.sources import title_from_url

    assert (
        title_from_url(
            "https://produto.mercadolivre.com.br/MLB-3456789012-cooktop-inducao-midea-4-bocas-_JM"
        )
        == "Cooktop inducao midea 4 bocas"
    )
    assert title_from_url("https://www.magazineluiza.com.br/p/dk40ahc5j6/") is None


def test_new_site_that_blocks_uses_the_link_name(session, monkeypatch):
    """Site novo que bloqueia usa o nome do link."""

    def blocked(url):
        """Simula o site bloqueando a leitura.

        Args:
            url: Link (ignorado).

        Raises:
            fetcher.BlockedError: Sempre.
        """
        raise preview_module.fetcher.BlockedError("A loja bloqueou a leitura desta página.")

    monkeypatch.setattr(preview_module.fetcher, "fetch", blocked)
    url = ("https://www.extra.com.br/cooktop-de-inducao-5-bocas-dako-select-com-2-zonas"
           "-flexiveis-e-vidro-ceramico-220v-preto/p/1582632342")  # fmt: skip
    result = preview_module.preview(session, url)
    assert result.price_from_search and result.store is None
    assert result.data.store_domain == "extra.com.br"
    assert result.data.title.startswith("Cooktop de inducao 5 bocas dako select")


ML_WALL = (
    "https://www.mercadolivre.com.br/gz/account-verification?go=https%3A%2F%2Fwww.mercadolivre"
    ".com.br%2Fp%2FMLB70126958%3Fmatt_tool%3D38524122%26pdp_filters%3Ditem_id%253AMLB6827583610"
    "&tid=3bbb1e48#origin=share&sid=share&wid=MLB6827583610"
)


def test_mercado_livre_short_link_goes_past_the_login_wall(session, monkeypatch):
    """meli.la abre a tela "verifique sua conta" do ML; o produto está no parâmetro go."""
    opened = []

    def fetch(url):
        """Registra o link aberto e devolve a tela de verificação do ML.

        Args:
            url: Link aberto.

        Returns:
            A tela de verificação.
        """
        opened.append(url)
        return FetchResult("<title>Mercado Libre</title>", ML_WALL, 200, True)

    monkeypatch.setattr(preview_module.fetcher, "fetch", fetch)
    result = preview(session, "https://meli.la/2NqusLd")
    assert opened == ["https://meli.la/2NqusLd"]  # a página do ML em si não é aberta
    assert result.store.slug == "mercadolivre" and result.price_from_search
    assert result.data.url == "https://www.mercadolivre.com.br/p/MLB70126958"
    assert result.data.title == ""  # o link do catálogo não traz o nome: a pessoa digita
    assert result.needs_title


def test_short_link_to_a_named_mercado_livre_page_takes_the_name_from_the_link(
    session, monkeypatch
):
    """Link curto para página do ML com nome no link usa esse nome."""
    wall = (
        "https://www.mercadolivre.com.br/gz/account-verification?go=https%3A%2F%2Fproduto."
        "mercadolivre.com.br%2FMLB-3456789012-cooktop-inducao-midea-4-bocas-_JM"
    )
    monkeypatch.setattr(
        preview_module.fetcher, "fetch", lambda url: FetchResult("", wall, 200, True)
    )
    result = preview(session, "https://meli.la/abc")
    assert result.data.title == "Cooktop inducao midea 4 bocas" and not result.needs_title


def test_store_that_blocks_and_link_without_name_asks_for_the_name(session, monkeypatch):
    """Loja que bloqueia com link sem nome pede o nome à pessoa."""
    monkeypatch.setattr(preview_module, "load_product", None)
    result = preview(session, "https://www.mercadolivre.com.br/p/MLB70126958")
    assert result.needs_title and result.price_from_search


def test_any_short_link_to_a_store_that_blocks_reading_uses_the_final_link(session, monkeypatch):
    """Link curto para loja que bloqueia leitura usa o link final.

    bit.ly, amzn.to, tinyurl…: segue o redirecionamento e decide pela loja de destino, sem
    abrir a página dela.
    """

    def no_fetch(url):
        """Falha se alguém tentar abrir a página.

        Args:
            url: Link (ignorado).

        Raises:
            AssertionError: Sempre.
        """
        raise AssertionError("a página da Magalu não deve ser aberta")

    monkeypatch.setattr(preview_module.fetcher, "resolve", lambda url: MAGALU_LINK)
    monkeypatch.setattr(preview_module.fetcher, "fetch", no_fetch)
    result = preview(session, "https://bit.ly/3xYzAbc")
    assert result.store.slug == "magalu" and result.price_from_search
    assert result.data.title == "Cooktop de inducao 5 bocas dako select painel touch"
    assert result.data.url.startswith("https://www.magazineluiza.com.br/")


def test_short_link_to_a_readable_store_reads_the_final_page(session, monkeypatch):
    """Link curto para loja legível lê a página final."""
    amazon = (FIXTURES / "html" / "real" / "amazon.com.br__1.html").read_text(encoding="utf-8")
    final = "https://www.amazon.com.br/dp/B082FQD17H"
    opened = []

    def fetch(url):
        """Registra o link aberto e devolve a página da Amazon.

        Args:
            url: Link aberto.

        Returns:
            A página salva da Amazon.
        """
        opened.append(url)
        return FetchResult(amazon, url, 200, False)

    monkeypatch.setattr(preview_module.fetcher, "resolve", lambda url: final)
    monkeypatch.setattr(preview_module.fetcher, "fetch", fetch)
    result = preview(session, "https://amzn.to/4abcdef")
    assert opened == [final] and result.store.slug == "amazon"


def test_short_link_that_redirects_to_the_login_wall_skips_the_page(session, monkeypatch):
    """Link curto que cai na tela de verificação não abre a página."""
    monkeypatch.setattr(preview_module.fetcher, "resolve", lambda url: ML_WALL)
    monkeypatch.setattr(preview_module.fetcher, "fetch", None)
    result = preview(session, "https://meli.la/2NqusLd")
    assert result.data.url == "https://www.mercadolivre.com.br/p/MLB70126958"


LEROY_LINK = (
    "https://www.leroymerlin.com.br/cooktop-de-inducao-5-bocas-dako-select-painel-touch_1572266843"
)


def _store_found_by_search(session):
    """Loja que entrou pela busca do Google: o app nunca abriu a página dela."""
    from app.sources import ensure_store

    found = ensure_store(session, LEROY_LINK, "Leroy Merlin")
    session.commit()
    assert found.adapter == "google_shopping"
    return found


def test_link_from_a_store_found_by_search_reads_the_page_when_the_store_allows(
    session, monkeypatch
):
    """Link de loja achada pela busca tenta ler a página, e com preço a prévia usa a página."""
    from decimal import Decimal

    from app.sources.base import ProductData

    found = _store_found_by_search(session)
    data = ProductData(
        title="Cooktop de Indução 5 Bocas Dako Select",
        url=LEROY_LINK,
        store_domain="leroymerlin.com.br",
        price_cash=Decimal("2499.00"),
    )
    readers = []
    monkeypatch.setattr(
        preview_module, "load_product", lambda url, adapter: readers.append(adapter) or data
    )
    result = preview(session, LEROY_LINK)
    assert readers == ["generic_jsonld"]
    assert not result.price_from_search and result.store.id == found.id
    assert result.data.price_cash == Decimal("2499.00")


@pytest.mark.parametrize(
    "failure",
    [
        preview_module.fetcher.BlockedError("403"),
        preview_module.fetcher.FetchError("tempo esgotado"),
        ValueError("página fora do padrão"),
    ],
)
def test_link_from_a_store_found_by_search_that_does_not_open_waits_for_the_search(
    session, monkeypatch, failure
):
    """Link de loja achada pela busca cuja página não abre fica esperando o preço da busca."""
    _store_found_by_search(session)

    def fails(url, adapter):
        """Simula a página que não abre.

        Args:
            url: Link (ignorado).
            adapter: Leitor (ignorado).

        Raises:
            Exception: A falha do parâmetro do teste.
        """
        raise failure

    monkeypatch.setattr(preview_module, "load_product", fails)
    result = preview(session, LEROY_LINK)
    assert result.price_from_search and result.data.price_cash is None
    assert result.data.title == "Cooktop de inducao 5 bocas dako select painel touch"


def test_page_of_a_store_found_by_search_without_price_waits_for_the_search(session, monkeypatch):
    """Página de loja achada pela busca que abre sem preço fica esperando o preço da busca."""
    from app.sources.base import ProductData

    _store_found_by_search(session)
    data = ProductData(title="Cooktop", url=LEROY_LINK, store_domain="leroymerlin.com.br")
    monkeypatch.setattr(preview_module, "load_product", lambda url, adapter: data)
    result = preview(session, LEROY_LINK)
    assert result.price_from_search and result.data.price_cash is None
