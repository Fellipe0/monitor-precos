from app.services import preview as preview_module
from app.services.preview import preview
from app.sources.fetcher import FetchResult
from helpers import FIXTURES


def test_short_link_uses_reader_of_destination_store(session, monkeypatch):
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
    def no_fetch(*args, **kwargs):
        raise AssertionError("a página da Magalu não deve ser aberta")

    monkeypatch.setattr(preview_module.fetcher, "fetch", no_fetch)
    monkeypatch.setattr(preview_module, "load_product", no_fetch)
    result = preview_module.preview(session, MAGALU_LINK)
    assert result.price_from_search and result.store.slug == "magalu"
    assert result.data.title == "Cooktop de inducao 5 bocas dako select painel touch"
    assert result.data.url.endswith("/p/dk40ahc5j6/ed/ck5b/")  # sem o rastreio
    assert result.data.price_cash is None


def test_title_from_url():
    from app.sources import title_from_url

    assert (
        title_from_url(
            "https://produto.mercadolivre.com.br/MLB-3456789012-cooktop-inducao-midea-4-bocas-_JM"
        )
        == "Cooktop inducao midea 4 bocas"
    )
    assert title_from_url("https://www.magazineluiza.com.br/p/dk40ahc5j6/") is None


def test_new_site_that_blocks_uses_the_link_name(session, monkeypatch):
    def blocked(url):
        raise preview_module.fetcher.BlockedError("A loja bloqueou a leitura desta página.")

    monkeypatch.setattr(preview_module.fetcher, "fetch", blocked)
    url = ("https://www.extra.com.br/cooktop-de-inducao-5-bocas-dako-select-com-2-zonas"
           "-flexiveis-e-vidro-ceramico-220v-preto/p/1582632342")  # fmt: skip
    result = preview_module.preview(session, url)
    assert result.price_from_search and result.store is None
    assert result.data.store_domain == "extra.com.br"
    assert result.data.title.startswith("Cooktop de inducao 5 bocas dako select")
