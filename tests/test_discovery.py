"""Descoberta: lojas que bloqueiam leitura usam o preço da busca (Google Shopping)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models import MatchStatus, Offer, PriceSnapshot, ProductLink, Store
from app.services import discovery, pricing
from app.sources import page_readable
from app.sources.base import Candidate, ProductData
from helpers import make_offer, make_product, store

TITLE = "Cooktop 4 Bocas de Inducao Electrolux Experience IE60P"
MAGALU = "https://www.magazineluiza.com.br/cooktop-electrolux-ie60p/p/eh1/"
KABUM = "https://www.kabum.com.br/produto/1/cooktop-electrolux-ie60p"


@pytest.fixture
def found(monkeypatch):
    """Fonte de busca falsa: devolve os candidatos postos nesta lista.

    Args:
        monkeypatch: Fixture do pytest para trocar as fontes.

    Returns:
        Lista de candidatos, que o teste preenche.
    """
    results = []
    monkeypatch.setattr(
        discovery, "SOURCES", {"serpapi": lambda session, query, **_: list(results)}
    )
    return results


@pytest.fixture
def pages(monkeypatch):
    """Leitura de página falsa: toda loja legível mostra o cooktop a R$ 1.890.

    Args:
        monkeypatch: Fixture do pytest para trocar load_product.

    Returns:
        Lista com os links lidos.
    """
    calls = []

    def load(url, adapter):
        """Registra o link e devolve a página do cooktop.

        Args:
            url: Link lido.
            adapter: Leitor da loja (ignorado).

        Returns:
            Os dados do produto.
        """
        calls.append(url)
        return ProductData(
            title=TITLE, url=url, store_domain="kabum.com.br", price_cash=Decimal("1890.00")
        )

    monkeypatch.setattr(discovery, "load_product", load)
    return calls


def cand(url, price, domain, **fields):
    """Candidato da SerpApi com o nome do cooktop de teste.

    Args:
        url: Link da oferta.
        price: Preço em texto.
        domain: Domínio da loja.
        **fields: Outros campos do candidato.

    Returns:
        O candidato.
    """
    return Candidate(
        title=TITLE, price=Decimal(price), store_domain=domain, url=url, source="serpapi", **fields
    )


def offer_at(session, url):
    """Oferta salva com o link dado.

    Args:
        session: Sessão do banco.
        url: Link da oferta.

    Returns:
        A oferta.
    """
    return session.exec(select(Offer).where(Offer.url == url)).one()


def test_blocked_store_uses_search_price(session, found, pages):
    """Loja que bloqueia leitura usa o preço da busca."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found += [cand(MAGALU, "1999.00", "magazineluiza.com.br"), cand(KABUM, "1950", "kabum.com.br")]
    discovery.discover(session, product.id)

    magalu = offer_at(session, MAGALU)
    assert (magalu.price_source, magalu.last_price, magalu.last_error) == (
        "serpapi", Decimal("1999.00"), None,
    )  # fmt: skip
    kabum = offer_at(session, KABUM)
    assert (kabum.price_source, kabum.last_price) == ("page", Decimal("1890.00"))
    assert pages == [KABUM]  # a página da Magalu nunca é aberta


def test_confirmed_blocked_offer_gets_new_price_weekly(session, found, pages):
    """Oferta confirmada de loja que bloqueia ganha preço novo na busca semanal."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found += [cand(MAGALU, "1999.00", "magazineluiza.com.br"), cand(KABUM, "1950", "kabum.com.br")]
    discovery.discover(session, product.id)
    for url in (MAGALU, KABUM):
        offer_at(session, url).match_status = MatchStatus.confirmed
    session.commit()

    found[:] = [
        cand(MAGALU, "1799.00", "magazineluiza.com.br"),
        cand(KABUM, "1950", "kabum.com.br"),
    ]
    pages.clear()
    discovery.discover(session, product.id)
    magalu = offer_at(session, MAGALU)
    assert magalu.last_price == Decimal("1799.00")
    assert (
        len(session.exec(select(PriceSnapshot).where(PriceSnapshot.offer_id == magalu.id)).all())
        == 2
    )
    assert pages == []  # Kabum confirmada é lida pelo monitor de 6h, não aqui


def test_installment_price_and_google_range_from_search(session, found, pages):
    """O preço parcelado e a faixa do Google vêm da busca."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    typical = (Decimal("2564"), Decimal("2799"))
    found += [
        cand(MAGALU, "2369.05", "magazineluiza.com.br", price_card=Decimal("2599.00"),
             typical_prices=typical),
    ]  # fmt: skip
    discovery.discover(session, product.id)
    magalu = offer_at(session, MAGALU)
    assert magalu.last_price == Decimal("2599.00")  # parcelado, não o à vista
    assert (product.typical_price_low, product.typical_price_high) == typical


def test_google_range_of_another_product_is_ignored(session, found, pages):
    """Faixa do Google de outro produto é ignorada."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    other = Candidate(
        title="Cooktop a Gás Continental 5 Bocas KC5GP", price=Decimal("900"),
        store_domain="magazineluiza.com.br", url=MAGALU, source="serpapi",
        typical_prices=(Decimal("800"), Decimal("1000")),
    )  # fmt: skip
    found.append(other)
    discovery.discover(session, product.id)
    assert product.typical_price_low is None


def test_only_some_stores_block_reading(session):
    """Só algumas lojas bloqueiam leitura."""
    adapters = {
        s.slug: s.adapter
        for s in (
            store(session, x) for x in ("magalu", "casasbahia", "kabum", "amazon", "mercadolivre")
        )
    }
    readable = {slug: page_readable(adapter) for slug, adapter in adapters.items()}
    assert readable == {
        "magalu": False, "casasbahia": False, "kabum": True, "amazon": True,
        "mercadolivre": False,  # sem credenciais da API
    }  # fmt: skip


MIDEA_SITE = "Forno Elétrico de Embutir 80L Touch Smart com Air fryer Midea - 220v"


def add_link(session, product, title=MIDEA_SITE):
    """Adiciona um link extra ao produto.

    Args:
        session: Sessão do banco.
        product: Produto.
        title: Nome que a página do link mostra.
    """
    session.add(
        ProductLink(product_id=product.id, url="https://www.midea.com.br/forno/p", title=title,
                    brand=product.brand)
    )  # fmt: skip
    session.commit()


def test_links_make_one_search_with_the_common_name(session, monkeypatch, pages):
    """Os nomes da Amazon e do site da Midea viram uma busca só, com o que têm em comum."""
    product = make_product(
        session, title="Forno de Elétrico de Embutir Midea Touch Smart 80 Litros TSI80P2",
        brand="Midea",
    )  # fmt: skip
    add_link(session, product)
    magalu = "https://www.magazineluiza.com.br/forno-midea-airfryer/p/1/"
    found = Candidate(
        title="Forno Elétrico de Embutir 80L Touch Smart com Air fryer Midea 220v",
        price=Decimal("3499.80"), store_domain="magazineluiza.com.br", url=magalu,
        source="serpapi",
    )  # fmt: skip
    queries = []

    def search(session, query, **_):
        """Registra a busca e devolve o candidato de teste.

        Args:
            session: Sessão do banco (ignorada).
            query: Termos da busca.
            **_: Ignorados.

        Returns:
            Lista com o candidato.
        """
        queries.append(query)
        return [found]

    monkeypatch.setattr(discovery, "SOURCES", {"serpapi": search})
    discovery.discover(session, product.id)
    assert queries == ["forno eletrico embutir midea touch smart 80l"]
    assert offer_at(session, magalu).match_status == MatchStatus.auto


def test_names_with_little_in_common_are_searched_one_by_one(session):
    """Nomes com pouco em comum são buscados um a um."""
    product = make_product(session, title="Cooktop Midea Even Pro 4 Bocas", brand="Midea")
    add_link(session, product, title="Placa de Indução Midea Built In Preta")
    queries = discovery.search_queries(discovery.names(session, product))
    assert len(queries) == 2  # em comum só "midea": a busca ficaria genérica


def test_common_name_keeps_the_brand(session):
    """A busca pelo nome comum mantém a marca."""
    product = make_product(session, title="Forno Elétrico Embutir 80L Touch Smart", brand="Midea")
    add_link(session, product, title="Forno Elétrico de Embutir 80 Litros Touch Smart Grill")
    queries = discovery.search_queries(discovery.names(session, product))
    assert queries == ["midea forno eletrico embutir 80l touch smart"]


def test_offer_counts_if_it_matches_any_name(session):
    """A oferta vale se bater com qualquer nome do produto."""
    product = make_product(session, title="Cafeteira Expresso Oster PrimaLatte", brand="Oster")
    add_link(session, product, title="Forno Elétrico de Embutir 80L Touch Smart Midea")
    candidate = Candidate(
        title="Forno Elétrico de Embutir 80L Touch Smart Midea", price=None, store_domain="",
        url="",
    )  # fmt: skip
    variants = discovery.names(session, product)
    assert discovery.match(product, candidate).status == "rejected"
    assert discovery.best_match(variants, candidate).status != "rejected"


def test_same_name_twice_is_searched_once(session, monkeypatch, pages):
    """O mesmo nome duas vezes é buscado uma vez."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    add_link(session, product, title="Outro título qualquer")  # marca+modelo: mesma busca
    session.exec(select(ProductLink)).one().model = "IE60P"
    session.commit()
    queries = []
    monkeypatch.setattr(
        discovery, "SOURCES", {"serpapi": lambda s, q, **_: queries.append(q) or []}
    )
    discovery.discover(session, product.id)
    assert queries == ["electrolux ie60p"]


def test_removed_terms_stay_out_when_a_link_redoes_the_search(session, monkeypatch, pages):
    """Termos tirados continuam fora quando um link refaz a busca."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    discovery.remove_term(session, product, "Electrolux")
    assert discovery.queries_for(session, product) == ["ie60p"]
    add_link(session, product, title="Cooktop Electrolux Indução 4 Bocas IE60P Preto")
    queries = []
    monkeypatch.setattr(
        discovery, "SOURCES", {"serpapi": lambda s, q, **_: queries.append(q) or []}
    )
    discovery.discover(session, product.id)
    assert queries and "ie60p" in queries[0]  # refeita com o link novo
    assert all("electrolux" not in q.lower().split() for q in queries)
    discovery.restore_term(session, product, "electrolux")
    assert product.search_removed is None


def test_last_search_term_stays(session):
    """O último termo da busca não sai."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    discovery.remove_term(session, product, "IE60P")
    discovery.remove_term(session, product, "Electrolux")
    discovery.remove_term(session, product, "inexistente")
    assert discovery.queries_for(session, product) == ["electrolux"]
    assert discovery.removed_terms(product) == ["ie60p"]


def test_brand_with_hyphen_is_not_repeated_in_the_search(session):
    """A marca com hífen não se repete na busca.

    "TP-Link" vira "tp" e "link": já em comum nos nomes, a marca não entra de novo.
    """
    title = "Roteador Tp-link Deco Be22 Mesh Wi-Fi 7"
    product = make_product(session, title=title, brand="TP-Link")
    add_link(session, product, title="Roteador Mesh TP-Link Deco BE22 Wi-Fi 7 Pack")
    assert discovery.queries_for(session, product) == ["roteador tp link deco be22 mesh wi fi 7"]
    discovery.remove_term(session, product, "link")
    assert discovery.queries_for(session, product) == ["roteador tp deco be22 mesh wi fi 7"]


def test_brand_and_model_search_is_normalized():
    """A busca por marca e modelo é normalizada."""
    product = SimpleNamespace(title="", brand="TP-Link", model="Deco BE22-Link")
    assert discovery.build_query(product) == "tp link deco be22"


def test_saved_offer_that_no_longer_matches_is_rejected(session, found, pages):
    """Oferta salva que não bate mais é rejeitada."""
    product = make_product(session, title="Forno Elétrico de Embutir 80L Midea", brand="Midea")
    url = "https://www.magazineluiza.com.br/forno-68l/p/2/"
    session.add(Offer(product_id=product.id, store_id=store(session, "magalu").id, url=url,
                      title="Forno 68L", match_status=MatchStatus.auto))  # fmt: skip
    session.commit()
    found.append(cand(url, "1098.99", "magazineluiza.com.br"))
    found[-1].title = "Forno Elétrico de Embutir 68L Midea, 220V"
    discovery.discover(session, product.id)
    assert offer_at(session, url).match_status == MatchStatus.rejected


def test_unknown_store_from_search_is_added(session, found, pages):
    """Loja desconhecida achada na busca é cadastrada."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    url = "https://www.precolandia.com.br/cooktop-electrolux-ie60p/p"
    found.append(cand(url, "2319.00", "precolandia.com.br", seller_name="Preçolandia"))
    discovery.discover(session, product.id)
    offer = offer_at(session, url)
    site = session.get(Store, offer.store_id)
    assert (site.name, site.domain, site.adapter) == (
        "Preçolandia", "precolandia.com.br", "google_shopping",
    )  # fmt: skip
    assert offer.last_price == Decimal("2319.00") and pages == []  # o site não é aberto


def test_blocked_store_is_not_consulted(session, found, pages):
    """Loja bloqueada pela pessoa não é consultada."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    kabum = store(session, "kabum")
    kabum.enabled = False
    session.commit()
    found.append(cand(KABUM, "1950", "kabum.com.br"))
    discovery.discover(session, product.id)
    assert session.exec(select(Offer)).all() == [] and pages == []


def test_lock_blocks_new_packs_but_keeps_saved_ones(session, found, pages):
    """A trava de pack barra packs novos, mas mantém os salvos."""
    product = make_product(session, title=TITLE, brand="Electrolux", allow_packs=False)
    found.append(Candidate(
        title=f"{TITLE} Kit 2", price=Decimal("3000.00"), store_domain="magazineluiza.com.br",
        url=MAGALU, source="serpapi", typical_prices=(Decimal("2800"), Decimal("3200")),
    ))  # fmt: skip
    discovery.discover(session, product.id)
    assert session.exec(select(Offer)).all() == []  # trava: nem salva, nem recusa

    product.allow_packs = True
    session.commit()
    discovery.discover(session, product.id)
    offer = offer_at(session, MAGALU)
    assert pricing.unit_price(offer.title, offer.last_price) == Decimal("1500.00")
    assert (product.typical_price_low, product.typical_price_high) == (
        Decimal("1400.00"), Decimal("1600.00"),
    )  # fmt: skip

    product.allow_packs = False  # o pack já salvo continua; pack de outra loja não entra
    session.commit()
    found[0].price = Decimal("2800.00")
    found.append(Candidate(
        title=f"{TITLE} Kit 2", price=Decimal("2900.00"), store_domain="kabum.com.br",
        url=KABUM, source="serpapi",
    ))  # fmt: skip
    discovery.discover(session, product.id)
    assert [o.url for o in session.exec(select(Offer)).all()] == [MAGALU]
    assert offer_at(session, MAGALU).last_price == Decimal("2800.00")


def card(title, source="Loja", several=False):
    """Produto da lista do Google Shopping, antes de abrir.

    Args:
        title: Nome do produto.
        source: Loja mostrada.
        several: Se tem várias lojas.

    Returns:
        O produto com title, source e several.
    """
    return SimpleNamespace(title=title, source=source, several=several)


def test_opens_google_products_by_name_kit_or_not(session):
    """Abre os produtos do Google pelo nome, kit ou não."""
    product = make_product(session, title=TITLE, brand="Electrolux", allow_packs=True)
    make_offer(session, product, "kabum")
    variants = discovery.names(session, product)
    cards = [
        card("Panela de Pressão Tramontina", several=True),
        card(TITLE, "KaBuM!", several=True),  # loja que o produto já tem: por último
        card(f"{TITLE} Kit 2"),
        card(f"{TITLE} Preto", several=True),
    ]
    choose = discovery._choose(session, product, variants, limit=3)
    assert choose(cards) == [3, 2, 1]  # a panela não é o produto
    assert choose(cards) == []  # o limite vale para a descoberta toda (todas as buscas)
    assert discovery._choose(session, product, variants, limit=2)(cards) == [3, 2]

    product.allow_packs = False
    assert discovery._choose(session, product, variants, limit=3)(cards) == [3, 1]
    # nada passa: abre o mais parecido que a trava aceita (as lojas têm nomes próprios)
    nothing = [card(f"{TITLE} Kit 2"), card("Panela de Pressão Tramontina")]
    assert discovery._choose(session, product, variants, limit=3)(nothing) == [1]

    # semana de atualizar: o de várias lojas antes, mesmo de loja que o produto já tem
    assert discovery._choose(session, product, variants, 3, new_first=False)(cards) == [1, 3]


def test_names_together_keep_voltage_and_need_common_words(session):
    """Os nomes juntos mantêm a voltagem e exigem as palavras comuns."""
    product = make_product(session, title="Cooktop de Indução 5 Bocas Dako Select 220v Preto",
                           brand="Dako")  # fmt: skip
    add_link(session, product, title="Cooktop de inducao 5 bocas dako select painel touch")
    variants = discovery.names(session, product)

    def status(title):
        """Decisão da comparação com todos os nomes do produto.

        Args:
            title: Nome do anúncio.

        Returns:
            "auto", "pending" ou "rejected".
        """
        return discovery.best_match(variants, discovery._named(title)).status

    assert status("Cooktop de Indução 5 Bocas Dako Select 127V") == "rejected"  # o link sem 220v
    assert status("Cooktop 5 Bocas Dako Select Painel Touch") == "auto"  # falta só "inducao"
    assert status("Cooktop Dako Select Painel Touch Preto") == "pending"  # faltam 3 de 6
    assert status("Cooktop Dako") == "rejected"  # faltam 4 de 6


def test_recheck_reviews_saved_offers_without_a_search(session):
    """A revisão confere as ofertas salvas sem gastar busca."""
    product = make_product(session, title="Lava Louças 14 Serviços Touch Plus Midea - 220v",
                           brand="Midea")  # fmt: skip
    wrong = make_offer(session, product, "magalu", title="Lava Louças 14 Serviços Midea 110V",
                       price_source="serpapi")  # fmt: skip
    vague = "Lava Louças 14 Serviços Touch Plus"  # sem a marca: pendente
    from_search = make_offer(session, product, "magalu", title=vague, price_source="serpapi")
    # Lida na página e batida pelo GTIN (nota 1.0): o nome sozinho não desfaz.
    by_gtin = make_offer(session, product, "kabum", title=vague, match_score=1.0)
    # Lida na página, automática só pelo nome: vale a regra de hoje.
    by_name = make_offer(session, product, "amazon", title=vague, match_score=0.86)
    discovery.recheck(session, product)
    assert wrong.match_status == MatchStatus.rejected
    assert from_search.match_status == MatchStatus.pending
    assert by_gtin.match_status == MatchStatus.auto
    assert by_name.match_status == MatchStatus.pending


def test_google_list_price_updates_the_offer_of_that_store(session, found, pages):
    """O preço da lista do Google atualiza a oferta daquela loja."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    week_ago = datetime.now(UTC) - timedelta(days=7)
    magalu = make_offer(session, product, "magalu", "2000.00", checked_at=week_ago,
                        price_source="serpapi", url=MAGALU)  # fmt: skip
    kabum = make_offer(session, product, "kabum", "1900.00", checked_at=week_ago, url=KABUM)

    def listed(title, price, seller):
        """Produto da lista do Google sem link.

        Args:
            title: Nome do anúncio.
            price: Preço em texto.
            seller: Loja mostrada.

        Returns:
            O candidato sem link.
        """
        return Candidate(title=title, price=Decimal(price), store_domain="", url="",
                         source="serpapi", seller_name=seller)  # fmt: skip

    found += [
        listed(f"{TITLE} Kit 2", "3000.00", "Magazine Luiza"),  # outra quantidade
        listed(TITLE, "1850.00", "Magazine Luiza"),
        listed(TITLE, "1700.00", "KaBuM!"),  # a Kabum lê a página: o preço vem de lá
    ]
    discovery.discover(session, product.id)
    assert (magalu.last_price, magalu.price_source) == (Decimal("1850.00"), "serpapi")
    assert kabum.last_price == Decimal("1900.00")


def test_recheck_leaves_likely_kit_pending(session):
    """A revisão deixa pendente o provável kit."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    for slug, price in [("kabum", "1900.00"), ("amazon", "1950.00"), ("magalu", "2000.00")]:
        make_offer(session, product, slug, price)
    kit = make_offer(session, product, "casasbahia", "5700.00", price_source="serpapi")
    discovery.recheck(session, product)
    assert kit.match_status == MatchStatus.pending  # 3 unidades das outras lojas
    variants, prices = discovery.names(session, product), pricing.unit_prices(session, product.id)
    assert discovery.match_reasons(variants, kit, prices)[-1].startswith("preço de 3 unidades")


def test_recheck_with_a_new_link_reviews_offer_read_on_the_page(session):
    """Link novo faz a revisão rever oferta lida na página.

    Caso real: a oferta entrou "automática" quando o produto só tinha o próprio nome; o
    link adicionado durante a busca deixou claro que é outro produto (cooktop portátil de
    1 boca).
    """
    product = make_product(session, title="Cooktop de Indução 5 Bocas Dako Select 220v Preto Com "
                           "Zonas Flexíveis", brand="Dako")  # fmt: skip
    portable = make_offer(session, product, "amazon", "218.40", match_score=0.856,
                          title="Cooktop de Indução Dako Portátil 1 Boca Preto 220v")  # fmt: skip
    add_link(session, product, title="Cooktop de Indução 5 Bocas Preto com 2 Zonas Flexíveis "
             "Dako Select 220V")  # fmt: skip
    discovery.recheck(session, product)
    assert portable.match_status == MatchStatus.rejected


def test_recheck_leaves_much_cheaper_offer_pending(session):
    """A revisão deixa pendente a oferta barata demais."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    for slug, price in [("kabum", "1900.00"), ("amazon", "1950.00")]:
        make_offer(session, product, slug, price, status=MatchStatus.confirmed)
    cheap = make_offer(session, product, "magalu", "300.00", price_source="serpapi")
    good_deal = make_offer(session, product, "casasbahia", "1400.00", price_source="serpapi")
    discovery.recheck(session, product)
    assert cheap.match_status == MatchStatus.pending
    assert good_deal.match_status == MatchStatus.auto  # 27% abaixo: oferta boa, fica
    variants, prices = discovery.names(session, product), pricing.unit_prices(session, product.id)
    assert discovery.match_reasons(variants, cheap, prices)[-1].startswith("menos da metade")


def test_broken_source_does_not_stop_the_others(session, monkeypatch, pages):
    """Fonte quebrada não para as outras."""

    def broken(session, query, **_):
        """Simula a API fora do ar.

        Args:
            session: Sessão do banco (ignorada).
            query: Termos da busca (ignorados).
            **_: Ignorados.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("API fora do ar")

    def disabled(session, query, **_):
        """Simula a fonte sem chave.

        Args:
            session: Sessão do banco (ignorada).
            query: Termos da busca (ignorados).
            **_: Ignorados.

        Raises:
            SourceDisabled: Sempre.
        """
        raise discovery.SourceDisabled("sem chave")

    monkeypatch.setattr(
        discovery, "SOURCES",
        {"quebrada": broken, "desligada": disabled,
         "ok": lambda session, query, **_: [cand(KABUM, "1950", "kabum.com.br")]},
    )  # fmt: skip
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    assert discovery.discover(session, product.id) == 1
    assert offer_at(session, KABUM).last_price == Decimal("1890.00")


def test_link_that_is_not_http_is_ignored(session, found, pages):
    """Link que não é http(s) é ignorado."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found.append(cand("javascript:alert(1)", "10", "kabum.com.br"))
    assert discovery.discover(session, product.id) == 0
    assert session.exec(select(Offer)).all() == []


def test_offer_the_user_rejected_never_comes_back(session, found, pages):
    """Oferta que a pessoa rejeitou nunca volta."""
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    rejected = make_offer(session, product, url=KABUM, status=MatchStatus.rejected)
    found.append(cand(KABUM, "1950", "kabum.com.br"))
    assert discovery.discover(session, product.id) == 0
    session.refresh(rejected)
    assert rejected.match_status == MatchStatus.rejected
    assert pages == []


def test_unreadable_page_keeps_the_error_and_search_price(session, found, monkeypatch):
    """Página ilegível guarda o erro e usa o preço da busca."""

    def fail(url, adapter):
        """Simula a loja bloqueando a leitura.

        Args:
            url: Link (ignorado).
            adapter: Leitor (ignorado).

        Raises:
            FetchError: Sempre.
        """
        raise discovery.FetchError("A loja bloqueou")

    monkeypatch.setattr(discovery, "load_product", fail)
    product = make_product(session, title=TITLE, brand="Electrolux", model="IE60P")
    found.append(cand(KABUM, "1950", "kabum.com.br"))
    discovery.discover(session, product.id)
    offer = offer_at(session, KABUM)
    assert offer.last_error == "A loja bloqueou"


def test_background_discovery_survives_errors_and_frees_the_product(session, monkeypatch):
    """A busca em segundo plano sobrevive a erros e libera o produto."""
    product = make_product(session, title=TITLE)

    def boom(*a, **k):
        """Simula a busca falhando.

        Args:
            *a: Ignorados.
            **k: Ignorados.

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("falhou")

    monkeypatch.setattr(discovery, "_discover", boom)
    assert discovery.reserve(product.id)
    discovery.run_reserved(product.id)  # não propaga o erro
    assert discovery.reserve(product.id)  # liberado para a próxima busca
    discovery.run_reserved(product.id)


@pytest.fixture
def link_prices(monkeypatch):
    """Preço do link pela busca comum do Google: {url: preço}; guarda os links buscados.

    Args:
        monkeypatch: Fixture do pytest para trocar link_price.

    Returns:
        Dicionário com "prices" ({url: preço}, que o teste preenche) e "asked" (links
        buscados).
    """
    state = {"prices": {}, "asked": []}

    def link_price(session, url, title):
        """Registra o link e devolve o preço posto pelo teste.

        Args:
            session: Sessão do banco (ignorada).
            url: Link da oferta.
            title: Nome do produto (ignorado).

        Returns:
            O preço do link, ou None.
        """
        state["asked"].append(url)
        return state["prices"].get(url)

    monkeypatch.setattr(discovery, "link_price", link_price)
    return state


def test_confirmed_offer_of_a_store_that_blocks_gets_the_price_of_its_link_in_google(
    session, found, link_prices
):
    """Oferta confirmada de loja que bloqueia pega o preço do link na busca do Google."""
    product = make_product(session, title=TITLE)
    offer = make_offer(session, product, slug="magalu", price=None,
                       status=MatchStatus.confirmed, url=MAGALU)  # fmt: skip
    link_prices["prices"][MAGALU] = Decimal("2499.00")
    discovery.discover(session, product.id)
    session.refresh(offer)
    assert offer.last_price == Decimal("2499.00") and offer.price_source == "google"
    assert link_prices["asked"] == [MAGALU]


def test_offer_already_priced_by_the_search_does_not_spend_another_search(
    session, found, link_prices
):
    """Oferta que a busca do Google Shopping já atualizou não gasta outra busca pelo link."""
    product = make_product(session, title=TITLE)
    make_offer(session, product, slug="magalu", price=None, status=MatchStatus.confirmed,
               url=MAGALU)  # fmt: skip
    found.append(cand(MAGALU, "2399.00", "magazineluiza.com.br"))
    discovery.discover(session, product.id)
    assert link_prices["asked"] == []


def test_readable_or_automatic_offers_are_not_searched_by_link(session, found, link_prices):
    """Oferta de loja legível ou que entrou sozinha não é buscada pelo link."""
    product = make_product(session, title=TITLE)
    make_offer(session, product, slug="kabum", price=None, status=MatchStatus.confirmed,
               url=KABUM)  # fmt: skip
    make_offer(session, product, slug="magalu", price=None, url=MAGALU)  # automática
    discovery.discover(session, product.id)
    assert link_prices["asked"] == []


def test_link_without_price_in_google_keeps_the_offer_without_price(session, found, link_prices):
    """Link sem preço no Google deixa a oferta sem preço e sem data de verificação."""
    product = make_product(session, title=TITLE)
    offer = make_offer(session, product, slug="magalu", price=None,
                       status=MatchStatus.confirmed, url=MAGALU)  # fmt: skip
    discovery.discover(session, product.id)
    session.refresh(offer)
    assert offer.last_price is None and offer.last_checked_at is None


def test_link_search_that_fails_does_not_stop_the_discovery(session, found, monkeypatch):
    """Falha na busca pelo link (cota esgotada) não interrompe a descoberta."""
    from app.sources.serpapi_shopping import QuotaExceededError

    def quota_over(session, url, title):
        """Simula a cota da SerpApi esgotada.

        Args:
            session: Sessão do banco (ignorada).
            url: Link da oferta (ignorado).
            title: Nome do produto (ignorado).

        Raises:
            QuotaExceededError: Sempre.
        """
        raise QuotaExceededError("Cota da SerpApi atingida")

    monkeypatch.setattr(discovery, "link_price", quota_over)
    product = make_product(session, title=TITLE)
    offer = make_offer(session, product, slug="magalu", price=None,
                       status=MatchStatus.confirmed, url=MAGALU)  # fmt: skip
    found.append(cand(KABUM, "1950", "kabum.com.br"))
    assert discovery.discover(session, product.id) == 1
    session.refresh(offer)
    assert offer.last_price is None
