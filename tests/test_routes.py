"""Testes das telas e ações do app (app/web/routes.py)."""

from datetime import timedelta
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient
from sqlmodel import select

from app.config import settings
from app.models import (
    Alert,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductLink,
    ProductStatus,
    Store,
    utcnow,
)
from app.money import brl
from app.services import adding, products
from app.services.preview import PreviewResult
from app.services.products import MONITORING_PER_KEY
from app.sources import serpapi_shopping
from app.sources.base import ProductData
from app.sources.fetcher import BlockedError
from app.web import routes
from helpers import make_offer, make_product, store


def test_health(client):
    """/health responde com o nome do app e o banco ok."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["app"] == "price-monitor" and response.json()["db"] is True


def test_index_empty(client):
    """Sem produtos, a tela Produtos diz que nada está sendo monitorado."""
    response = client.get("/")
    assert response.status_code == 200
    assert "Nenhum produto sendo monitorado" in response.text


def test_theme_choice_and_icon_in_every_page(client: TestClient) -> None:
    """Toda tela traz o seletor de tema, o letreiro em pixel art e a aba nas duas cores."""
    html = client.get("/").text
    head = html[: html.index("</head>")]
    assert "/static/theme.js" in head  # aplica o tema antes de desenhar: sem piscar
    assert 'id="favicon"' in head and 'data-dark="' in head and "icon-dark.png" in head
    for option in ("system", "light", "dark"):
        assert f'data-theme-option="{option}"' in html
    for layout in ("line", "stack"):
        for theme in ("light", "dark"):
            assert f"/static/wordmark-{layout}-{theme}.svg" in html


def test_preview_shows_product(client, session, monkeypatch):
    """A prévia mostra nome, preço e loja do produto."""
    data = ProductData(
        title="Mouse Logitech G203", url="https://www.kabum.com.br/produto/1",
        store_domain="kabum.com.br", price_cash=Decimal("149.90"),
    )  # fmt: skip
    monkeypatch.setattr(
        adding, "preview", lambda s, url: PreviewResult(data=data, store=store(session, "kabum"))
    )
    response = client.post("/preview", data={"url": "https://www.kabum.com.br/produto/1"})
    assert response.status_code == 200
    assert "Mouse Logitech G203" in response.text and "R$ 149,90" in response.text
    assert "Monitorar" in response.text


def test_preview_reports_blocked_page(client, monkeypatch):
    """A prévia informa quando a loja bloqueou a leitura."""

    def blocked(s, url):
        """Simula a loja bloqueando a leitura.

        Args:
            s: Sessão do banco (ignorada).
            url: Link (ignorado).

        Raises:
            BlockedError: Sempre.
        """
        raise BlockedError("x")

    monkeypatch.setattr(adding, "preview", blocked)
    response = client.post("/preview", data={"url": "https://www.amazon.com.br/dp/1"})
    assert response.status_code == 200
    assert "bloqueou" in response.text


def test_preview_rejects_internal_url(client):
    """A prévia recusa link para endereço interno."""
    response = client.post("/preview", data={"url": "http://127.0.0.1:8765/health"})
    assert "Link inválido" in response.text


def test_create_product_saves_source_offer(client, session, monkeypatch):
    """Salvar o produto salva também a oferta do link colado."""
    monkeypatch.setattr(routes, "validate_url", lambda url: None)
    response = client.post(
        "/products",
        data={
            "url": "https://www.kabum.com.br/produto/1", "title": "Mouse Logitech G203",
            "price_cash": "149.90", "in_stock": "true", "condition": "new",
        },
        follow_redirects=False,
    )  # fmt: skip
    assert response.status_code == 303
    product = session.exec(select(Product)).one()
    offer = session.exec(select(Offer)).one()
    assert offer.match_status == MatchStatus.confirmed and offer.last_price == Decimal("149.90")
    # descoberta rodou em segundo plano (sem fontes configuradas) e calculou a referência
    assert product.reference_price == Decimal("149.90")
    page = client.get(response.headers["location"])
    assert page.status_code == 200 and "Buscando ofertas" not in page.text


def test_mark_as_purchased(client, session):
    """O botão "Comprei" marca o produto como comprado."""
    product = make_product(session)
    response = client.post(
        f"/products/{product.id}/status",
        data={"status": "purchased"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 204 and "msg=purchased" in response.headers["HX-Redirect"]
    session.refresh(product)
    assert product.status == ProductStatus.purchased and product.purchased_at is not None


def test_confirm_pending_offer_recomputes_reference(client, session):
    """Confirmar uma oferta pendente recalcula o valor médio."""
    product = make_product(session)
    for slug, price in [("kabum", "100"), ("magalu", "110")]:
        make_offer(session, product, slug, price)
    pending = make_offer(session, product, "amazon", "120", status=MatchStatus.pending)
    response = client.post(f"/offers/{pending.id}/match", data={"decision": "confirmed"})
    assert response.status_code == 200
    session.refresh(product)
    assert product.reference_price == Decimal("110.00")


def test_removed_offer_goes_to_the_not_matching_list_and_can_come_back(client, session):
    """Oferta removida vai para a lista das que não batem e pode voltar."""
    product = make_product(session)
    kept = make_offer(session, product, "kabum", "100", title="Produto Teste Kabum")
    wrong = make_offer(session, product, "amazon", "12", title="Capinha do Produto Teste")
    response = client.post(f"/offers/{wrong.id}/match", data={"decision": "rejected"})
    assert response.status_code == 200
    session.refresh(wrong)
    assert wrong.match_status == MatchStatus.rejected
    table, removed = response.text.split("Ofertas que não coincidem (1)")
    assert "Capinha do Produto Teste" not in table and "Produto Teste Kabum" in table
    assert "Capinha do Produto Teste" in removed
    assert f"/offers/{kept.id}/match" in table  # botão de remover em cada oferta da tabela
    back = client.post(f"/offers/{wrong.id}/match", data={"decision": "confirmed"})
    assert "Ofertas que não coincidem (" not in back.text
    session.refresh(wrong)
    assert wrong.match_status == MatchStatus.confirmed


def test_threshold_validation(client, session):
    """O gatilho do alerta só aceita número entre 0 e 90."""
    product = make_product(session)
    assert client.post(f"/products/{product.id}/threshold", data={"pct": "abc"}).status_code == 400
    assert client.post(f"/products/{product.id}/threshold", data={"pct": "95"}).status_code == 400
    ok = client.post(
        f"/products/{product.id}/threshold", data={"pct": "7,5"}, follow_redirects=False
    )
    assert ok.status_code == 303
    session.refresh(product)
    assert product.alert_threshold_pct == Decimal("7.5")


def test_cross_site_post_is_refused(client, session):
    """Formulário vindo de outro site é recusado."""
    product = make_product(session)
    response = client.post(
        f"/products/{product.id}/status",
        data={"status": "paused"},
        headers={"Origin": "https://site-malicioso.example"},
    )
    assert response.status_code == 403


def test_foreign_host_header_is_refused(client):
    """Host diferente de localhost é recusado (DNS rebinding)."""
    assert client.get("/", headers={"Host": "rebind.example"}).status_code == 400


def test_unknown_product_404_page(client):
    """Produto que não existe mostra a página 404."""
    response = client.get("/products/999")
    assert response.status_code == 404 and "não encontrado" in response.text.lower()


def test_debug_route_off_by_default(client):
    """A rota de teste de notificação fica desligada por padrão."""
    assert client.post("/debug/test-notification").status_code == 404


def test_offers_cheapest_first_with_deviation_badge(client, session):
    """As ofertas vêm da mais barata, com o desvio do valor médio."""
    product = make_product(session, reference_price=Decimal("1000.00"))
    for slug, price in [("magalu", "1200"), ("kabum", "800"), ("amazon", "1005")]:
        make_offer(session, product, slug, price)
    html = client.get(f"/products/{product.id}/offers").text
    rows = [html.index(name) for name in ("Kabum", "Amazon", "Magalu")]
    assert rows == sorted(rows)  # do menor preço para o maior
    assert 'dev-below"' in html and "−20,0%" in html
    assert 'dev-avg"' in html and "+0,5%" in html
    assert 'dev-above"' in html and "+20,0%" in html


def test_switch_on_card_pauses_and_returns_the_list(client, session):
    """O switch do card pausa e devolve a lista."""
    product = make_product(session, title="Cooktop")
    response = client.post(
        f"/products/{product.id}/status", data={"status": "paused", "back": "list"}
    )
    assert response.status_code == 200 and 'id="product-list"' in response.text
    assert "Sem monitorar" in response.text
    session.refresh(product)
    assert product.status == ProductStatus.paused


def test_monitoring_comes_first_on_one_screen(client, session):
    """Os monitorados vêm primeiro, numa tela só, sem os da lixeira."""
    make_product(session, title="Pausado A", status=ProductStatus.paused)
    make_product(session, title="Monitorado B")
    make_product(session, title="Na lixeira C", status=ProductStatus.trashed)
    html = client.get("/").text
    assert html.index("Monitorado B") < html.index("Sem monitorar") < html.index("Pausado A")
    assert "Na lixeira C" not in html


def test_trash_stops_monitoring_and_restore_pauses(client, session):
    """A lixeira para o monitoramento; restaurar deixa pausado."""
    product = make_product(session, title="Cooktop")
    response = client.post(f"/products/{product.id}/trash", data={"back": "list"})
    assert "Ver lixeira" in response.text and "Cooktop" not in response.text
    session.refresh(product)
    assert product.status == ProductStatus.trashed and product.trashed_at is not None
    trash = client.get("/trash").text
    assert "Cooktop" in trash and "30 dias" in trash

    client.post(f"/products/{product.id}/restore")
    session.refresh(product)
    assert product.status == ProductStatus.paused and product.trashed_at is None


def test_delete_from_trash_removes_everything(client, session):
    """Apagar da lixeira remove produto, ofertas, histórico e alertas."""
    product = make_product(session, status=ProductStatus.trashed, trashed_at=utcnow())
    offer = make_offer(session, product, "kabum", "100")
    session.add(Alert(product_id=product.id, offer_id=offer.id, price=1, reference_price=2))
    session.commit()
    response = client.post(f"/products/{product.id}/delete", headers={"HX-Request": "true"})
    assert response.status_code == 204 and response.headers["HX-Redirect"].startswith("/trash")
    session.expire_all()
    for model in (Product, Offer, PriceSnapshot, Alert):
        assert session.exec(select(model)).all() == []


def test_only_trashed_product_can_be_deleted(client, session):
    """Só produto na lixeira pode ser apagado."""
    product = make_product(session)
    assert client.post(f"/products/{product.id}/delete").status_code == 400
    assert session.get(Product, product.id) is not None


def test_trash_empties_itself_after_30_days(session):
    """A lixeira se esvazia sozinha depois de 30 dias."""
    old = make_product(
        session, status=ProductStatus.trashed, trashed_at=utcnow() - timedelta(days=30)
    )
    make_offer(session, old, "kabum", "100")
    recent = make_product(
        session, status=ProductStatus.trashed, trashed_at=utcnow() - timedelta(days=29)
    )
    old_id, recent_id = old.id, recent.id
    assert products.purge_expired(session) == 1
    session.expire_all()
    assert session.get(Product, old_id) is None
    assert products.days_left(session.get(Product, recent_id)) == 1
    assert session.exec(select(Offer)).all() == []


def fill_slots(session, n=MONITORING_PER_KEY):
    """Ocupa as vagas de produtos monitorados.

    Args:
        session: Sessão do banco.
        n: Quantos produtos criar.

    Returns:
        Os produtos criados.
    """
    return [make_product(session, title=f"Produto {i}") for i in range(n)]


def create(client, monkeypatch):
    """Salva um produto novo pelo formulário.

    Args:
        client: Cliente do app.
        monkeypatch: Fixture do pytest para pular a validação do link.

    Returns:
        A resposta, sem seguir o redirecionamento.
    """
    monkeypatch.setattr(routes, "validate_url", lambda url: None)
    return client.post(
        "/products",
        data={"url": "https://www.kabum.com.br/produto/9", "title": "Novo", "price_cash": "10"},
        follow_redirects=False,
    )


def test_limit_of_monitored_products(client, session, monkeypatch):
    """Sem vaga, o produto novo não é salvo."""
    items = fill_slots(session)
    response = create(client, monkeypatch)
    assert response.headers["location"] == "/?msg=full"
    assert len(session.exec(select(Product)).all()) == MONITORING_PER_KEY
    assert f"{MONITORING_PER_KEY} de {MONITORING_PER_KEY} vagas" in client.get("/").text

    client.post(f"/products/{items[0].id}/status", data={"status": "paused"})
    assert create(client, monkeypatch).headers["location"].endswith("msg=created")


def test_turning_monitoring_on_needs_a_free_slot(client, session):
    """Voltar a monitorar precisa de vaga."""
    paused = make_product(session, status=ProductStatus.paused)
    fill_slots(session)
    response = client.post(
        f"/products/{paused.id}/status", data={"status": "monitoring", "back": "list"}
    )
    assert "Pause um para abrir vaga" in response.text
    session.refresh(paused)
    assert paused.status == ProductStatus.paused


def test_purchased_product_frees_a_slot(client, session):
    """Produto comprado libera uma vaga."""
    items = fill_slots(session)
    client.post(f"/products/{items[0].id}/status", data={"status": "purchased"})
    assert f"{MONITORING_PER_KEY - 1} de {MONITORING_PER_KEY} vagas" in client.get("/").text


def test_preview_hides_monitor_button_when_full(client, session, monkeypatch):
    """Sem vaga, a prévia esconde o botão Monitorar."""
    fill_slots(session)
    data = ProductData(title="Mouse", url="https://www.kabum.com.br/produto/1",
                       store_domain="kabum.com.br", price_cash=Decimal("10"))  # fmt: skip
    monkeypatch.setattr(adding, "preview", lambda s, url: PreviewResult(data=data, store=None))
    html = client.post("/preview", data={"url": data.url}).text
    assert "Pause um para" in html and ">Monitorar<" not in html


def link_preview(monkeypatch, url, store=None, title="Forno Elétrico 80L Air fryer Midea"):
    """Faz a leitura de qualquer link devolver o forno de teste.

    Args:
        monkeypatch: Fixture do pytest para trocar a prévia.
        url: Endereço da página.
        store: Loja do link, se conhecida.
        title: Nome que a página mostra.
    """
    data = ProductData(title=title, url=url, store_domain=url.split("/")[2], gtin="7908198022503",
                       price_cash=Decimal("3499.80"))  # fmt: skip
    monkeypatch.setattr(adding, "preview", lambda s, u: PreviewResult(data=data, store=store))


def test_add_link_from_another_site(client, session, monkeypatch):
    """Link de outro site vira mais um nome do produto e refaz a busca."""
    product = make_product(session, title="Forno Midea TSI80P2", brand="Midea")
    link_preview(monkeypatch, "https://www.midea.com.br/forno/p")
    response = client.post(
        f"/products/{product.id}/links", data={"url": "https://www.midea.com.br/forno/p?utm=x"},
        headers={"HX-Request": "true"},
    )  # fmt: skip
    assert response.headers["HX-Redirect"].endswith("msg=link_added")
    link = session.exec(select(ProductLink)).one()
    assert (link.url, link.brand, link.gtin) == (
        "https://www.midea.com.br/forno/p", "Midea", "7908198022503",
    )  # fmt: skip
    offer = session.exec(select(Offer)).one()  # site novo: vira loja lida direto
    site = session.get(Store, offer.store_id)
    assert (site.domain, site.adapter) == ("midea.com.br", "generic_jsonld")
    page = client.get(f"/products/{product.id}").text
    assert "Forno Elétrico 80L Air fryer Midea" in page and "Adicionar link" in page

    again = client.post(
        f"/products/{product.id}/links", data={"url": "https://www.midea.com.br/forno/p"}
    )
    assert "já está neste produto" in again.text

    client.post(f"/products/{product.id}/links/{link.id}/delete")
    assert session.exec(select(ProductLink)).all() == []


def test_link_from_approved_store_is_also_an_offer(client, session, monkeypatch):
    """Link de loja liberada entra também como oferta."""
    product = make_product(session, title="Forno Midea TSI80P2", brand="Midea")
    url = "https://www.kabum.com.br/produto/123/forno-midea"
    link_preview(monkeypatch, url, store=store(session, "kabum"))
    client.post(f"/products/{product.id}/links", data={"url": url})
    offer = session.exec(select(Offer)).one()
    assert offer.match_status == MatchStatus.confirmed and offer.last_price == Decimal("3499.80")


def test_unreadable_link_shows_error(client, session, monkeypatch):
    """Link que não pôde ser lido mostra o erro."""
    product = make_product(session)

    def blocked(s, u):
        """Simula a loja bloqueando a leitura.

        Args:
            s: Sessão do banco (ignorada).
            u: Link (ignorado).

        Raises:
            BlockedError: Sempre.
        """
        raise BlockedError("403")

    monkeypatch.setattr(adding, "preview", blocked)
    response = client.post(
        f"/products/{product.id}/links", data={"url": "https://www.magazineluiza.com.br/x/p/1/"}
    )
    assert "bloqueou a leitura" in response.text
    assert session.exec(select(ProductLink)).all() == []


def test_purge_removes_links(session):
    """Apagar o produto de vez remove também os links extras."""
    product = make_product(session, status=ProductStatus.trashed, trashed_at=utcnow())
    session.add(ProductLink(product_id=product.id, url="https://x.example/p", title="x"))
    session.commit()
    products.purge(session, product.id)
    assert session.exec(select(ProductLink)).all() == []


def test_discover_now_starts_search(client, session, monkeypatch):
    """O botão "Buscar ofertas de novo" começa a busca."""
    product = make_product(session)
    started = []

    def fake_run(product_id):
        """Registra a busca pedida e libera o produto, sem buscar.

        Args:
            product_id: Id do produto.
        """
        started.append(product_id)
        routes.discovery._running.discard(product_id)

    monkeypatch.setattr(routes.discovery, "run_reserved", fake_run)
    response = client.post(f"/products/{product.id}/discover", headers={"HX-Request": "true"})
    assert response.headers["HX-Redirect"].endswith("msg=searching")
    assert started == [product.id]
    assert "Buscar ofertas de novo" in client.get(f"/products/{product.id}").text


def test_discover_now_while_running(client, session, monkeypatch):
    """Com a busca já rodando, avisa em vez de começar outra."""
    product = make_product(session)
    routes.discovery.reserve(product.id)
    try:
        response = client.post(f"/products/{product.id}/discover", follow_redirects=False)
        assert response.headers["location"].endswith("msg=already_searching")
    finally:
        routes.discovery._running.discard(product.id)


def test_blocked_store_disappears_and_leaves_the_average(client, session):
    """Loja bloqueada some das ofertas e sai do valor médio; desbloqueada, volta."""
    product = make_product(session, title="Forno Midea 80L")
    make_offer(session, product, "kabum", "1000")
    shopee = make_offer(session, product, "amazon", "500")
    routes.pricing.update_reference(session, product.id)
    assert product.reference_price == Decimal("750.00")

    response = client.post(
        f"/stores/{shopee.store_id}/block", data={"back": f"/products/{product.id}"},
        follow_redirects=False,
    )  # fmt: skip
    assert response.headers["location"] == f"/products/{product.id}?msg=blocked"
    session.refresh(product)
    assert product.reference_price == Decimal("1000.00")
    page = client.get(f"/products/{product.id}").text
    assert "Amazon" not in page.split("Lojas bloqueadas")[0].split("Ofertas")[1]
    stores = client.get("/stores").text
    blocked, allowed = stores.split('id="bloqueadas"')[1].split("Liberadas")
    assert "Amazon" in blocked and "Amazon" not in allowed and "Kabum" in allowed
    assert f'hx-post="/stores/{shopee.store_id}/unblock"' in blocked
    # menu Lojas mostra quantas bloqueadas
    assert 'count-warn">1<span class="count-word"> bloqueada</span>' in stores

    client.post(f"/stores/{shopee.store_id}/unblock")
    session.refresh(product)
    assert product.reference_price == Decimal("750.00")
    stores = client.get("/stores").text
    assert "Nenhuma loja bloqueada" in stores
    assert f'hx-post="/stores/{shopee.store_id}/block"' in stores

    response = client.post(f"/stores/{shopee.store_id}/block", follow_redirects=False)
    assert response.headers["location"] == "/stores?msg=blocked"  # bloqueio pela página Lojas


def test_add_magalu_link_without_opening_the_page(client, session, monkeypatch):
    """Link da Magalu é adicionado sem abrir a página."""
    product = make_product(
        session, title="Cooktop de Indução 5 Bocas Dako Select 220v", brand="Dako"
    )
    started = []

    def fake_run(product_id):
        """Registra a busca pedida e libera o produto, sem buscar.

        Args:
            product_id: Id do produto.
        """
        started.append(product_id)
        routes.discovery._running.discard(product_id)

    monkeypatch.setattr(routes.discovery, "run_reserved", fake_run)
    url = ("https://www.magazineluiza.com.br/cooktop-de-inducao-5-bocas-dako-select-painel-touch"
           "/p/dk40ahc5j6/ed/ck5b/?seller_id=ebomdecomprar&ads=patrocinado")  # fmt: skip
    response = client.post(
        f"/products/{product.id}/links", data={"url": url}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 204 and response.headers["HX-Redirect"].endswith("link_added")
    link = session.exec(select(ProductLink)).one()
    assert link.title == "Cooktop de inducao 5 bocas dako select painel touch"
    offer = session.exec(select(Offer)).one()
    assert offer.last_price is None and offer.match_status == MatchStatus.confirmed
    assert started == [product.id]  # a busca já sai pelo Google


def test_unexpected_link_error_is_a_message_not_500(client, session, monkeypatch):
    """Erro inesperado ao ler o link vira mensagem, não erro 500."""
    product = make_product(session)

    def broken(s, u):
        """Simula um erro inesperado.

        Args:
            s: Sessão do banco (ignorada).
            u: Link (ignorado).

        Raises:
            RuntimeError: Sempre.
        """
        raise RuntimeError("algo estranho")

    monkeypatch.setattr(adding, "preview", broken)
    response = client.post(f"/products/{product.id}/links", data={"url": "https://x.example/p"})
    assert response.status_code == 200 and "Não deu para ler este link" in response.text


def test_blocked_new_site_becomes_a_search_price_store(client, session, monkeypatch):
    """Site novo que bloqueia vira loja com preço pela busca."""
    product = make_product(session, title="Cooktop Dako Select 5 Bocas", brand="Dako")
    url = "https://www.extra.com.br/cooktop-de-inducao-5-bocas-dako-select/p/1582632342"
    data = ProductData(title="Cooktop de inducao 5 bocas dako select", url=url,
                       store_domain="extra.com.br")  # fmt: skip
    monkeypatch.setattr(
        adding, "preview", lambda s, u: PreviewResult(data=data, store=None, price_from_search=True)
    )
    client.post(f"/products/{product.id}/links", data={"url": url})
    offer = session.exec(select(Offer)).one()
    site = session.get(Store, offer.store_id)
    assert (site.domain, site.adapter) == ("extra.com.br", "google_shopping")


def test_search_terms_are_removed_and_restored_on_the_product_page(client, session):
    """Termos da busca são tirados e devolvidos na página do produto."""
    product = make_product(session, title="Forno Midea TSI80P2", brand="Midea", model="TSI80P2")
    page = client.get(f"/products/{product.id}").text
    assert "Termos da busca" in page and "Tirar o termo tsi80p2" in page

    url = f"/products/{product.id}/terms"
    removed = client.post(f"{url}/remove", data={"term": "tsi80p2"})
    assert 'id="search-terms"' in removed.text and "Tirar o termo tsi80p2" not in removed.text
    assert "Devolver o termo tsi80p2" in removed.text
    assert "Tirar o termo" not in removed.text  # sobrou só "Midea": o último termo não sai
    restored = client.post(f"{url}/restore", data={"term": "tsi80p2"})
    assert "Tirar o termo tsi80p2" in restored.text and "Tirados da busca" not in restored.text

    assert "Devolver o termo midea" in client.post(f"{url}/remove", data={"term": "midea"}).text
    assert "Tirados da busca" not in client.post(f"{url}/reset").text
    session.refresh(product)
    assert product.search_removed is None

    product.status = ProductStatus.trashed
    session.commit()
    assert client.post(f"{url}/remove", data={"term": "midea"}).status_code == 400
    assert "Tirar o termo" not in client.get(f"/products/{product.id}").text


def test_serpapi_tag_manages_keys(client, session, monkeypatch):
    """A tag da SerpApi abre as chaves para adicionar, trocar e remover."""

    def account(request):  # a SerpApi aceita a chave: 3 buscas usadas no mês
        """A SerpApi aceita a chave: 3 buscas usadas no mês.

        Args:
            request: Requisição feita.

        Returns:
            Resposta 200 com o uso do mês.
        """
        return httpx.Response(200, json={"this_month_usage": 3})

    monkeypatch.setattr(
        serpapi_shopping, "_client", lambda: httpx.Client(transport=httpx.MockTransport(account))
    )
    home = client.get("/").text
    assert 'hx-get="/serpapi/keys"' in home and "API desligada" in home
    assert 'id="confirm-modal"' in home  # confirmação no padrão do app, não a do navegador
    assert "Nenhuma chave ainda" in client.get("/serpapi/keys").text

    added = client.post("/serpapi/keys", data={"key": "chave-nova-000001"})
    assert added.headers["HX-Trigger"] == "serpapi-keys-changed"
    assert "Chave adicionada" in added.text and "•••• 0001" in added.text
    assert "chave-nova-000001" not in added.text  # a tela nunca mostra a chave inteira
    assert f"3 de {settings.serpapi_monthly_limit} no mês" in added.text

    refused = client.post("/serpapi/keys", data={"key": "x"})
    assert "não parece" in refused.text and "HX-Trigger" not in refused.headers

    key_id = serpapi_shopping.keys(session)[0].id
    client.post(f"/serpapi/keys/{key_id}", data={"key": "chave-trocada-0002"})
    assert "•••• 0002" in client.get("/serpapi/keys").text
    assert "API ligada" in client.get("/").text

    removed = client.post(f"/serpapi/keys/{key_id}/delete")
    assert "Chave removida" in removed.text and "Nenhuma chave ainda" in removed.text


def test_pack_offer_shows_unit_price_and_stays_when_locked(client, session):
    """Oferta em pack mostra o preço por unidade e fica com a trava ligada."""
    product = make_product(session, title="Roteador Deco BE22", allow_packs=True)
    make_offer(session, product, "kabum", "1000.00")
    make_offer(session, product, "amazon", "2400.00", title="Roteador Deco BE22 Pack com 3")
    page = client.get(f"/products/{product.id}").text
    assert "Pack com 3: compra de 3 unidades obrigatória" in page and brl(Decimal(800)) in page
    assert "pack pelo preço por unidade" in page and "Aceitar packs" in page
    assert 'type="checkbox" checked' in page

    locked = client.post(
        f"/products/{product.id}/packs", data={"allow": "false"}, headers={"HX-Request": "true"}
    )
    assert locked.headers["HX-Redirect"].endswith("msg=packs_off")
    page = client.get(f"/products/{product.id}").text
    assert "Pack com 3: compra de 3 unidades obrigatória" in page  # o já salvo fica
    assert 'type="checkbox" checked' not in page
    session.refresh(product)
    assert product.reference_price == Decimal("900.00")


def test_card_marks_product_with_offer_to_confirm(client, session):
    """O card marca o produto com oferta para confirmar."""
    waiting = make_product(session, title="Roteador Deco BE22")
    make_offer(session, waiting, "kabum", "500.00")
    make_offer(session, waiting, "amazon", "1300.00", status=MatchStatus.pending)
    calm = make_product(session, title="Cooktop Electrolux IE60P")
    make_offer(session, calm, "kabum", "2000.00")

    home = client.get("/").text
    assert home.count("has-pending") == 1 and home.count('class="pending-dot"') == 1
    assert "1 oferta para confirmar" in home
    page = client.get(f"/products/{waiting.id}").text
    assert "Confirme se esse produto coincide" in page


ML_CATALOG = "https://www.mercadolivre.com.br/p/MLB70126958"


def _nameless(session):
    """Prévia de link do Mercado Livre sem nome, que pede o nome.

    Args:
        session: Sessão do banco.

    Returns:
        A prévia.
    """
    data = ProductData(title="", url=ML_CATALOG, store_domain="mercadolivre.com.br")
    return PreviewResult(
        data=data, store=store(session, "mercadolivre"), price_from_search=True, needs_title=True
    )


def test_link_without_name_asks_the_user_to_type_it(client, session, monkeypatch):
    """Link sem nome pede que a pessoa digite."""
    monkeypatch.setattr(adding, "preview", lambda s, u: _nameless(session))
    response = client.post("/preview", data={"url": "https://meli.la/2NqusLd"})
    assert "Nome do produto" in response.text
    assert 'name="title" type="text"' in response.text and "required" in response.text
    assert 'type="hidden" name="title"' not in response.text
    assert ML_CATALOG in response.text  # salva o link do produto, não o curto


def test_product_without_name_is_not_saved(client, session, monkeypatch):
    """Produto sem nome não é salvo."""
    monkeypatch.setattr(routes, "validate_url", lambda url: None)
    response = client.post(
        "/products", data={"url": ML_CATALOG, "title": "   ", "price_from_search": "true"}
    )
    assert response.status_code == 400 and "nome do produto" in response.text
    assert session.exec(select(Product)).all() == []


def test_link_without_name_added_to_a_product_uses_the_product_name(client, session, monkeypatch):
    """Link sem nome adicionado ao produto usa o nome do produto."""
    product = make_product(session, title="Cooktop Dako Select 5 Bocas", brand="Dako")
    monkeypatch.setattr(adding, "preview", lambda s, u: _nameless(session))
    client.post(f"/products/{product.id}/links", data={"url": "https://meli.la/2NqusLd"})
    link = session.exec(select(ProductLink)).one()
    offer = session.exec(select(Offer)).one()
    assert link.url == ML_CATALOG
    assert link.title == offer.title == "Cooktop Dako Select 5 Bocas"


LEROY_LINK = (
    "https://www.leroymerlin.com.br/cooktop-de-inducao-5-bocas-dako-select-painel-touch_1572266843"
)


def test_link_that_opens_makes_a_store_found_by_search_readable(client, session, monkeypatch):
    """Colar de novo o link de uma oferta sem preço e a página abrir faz a loja ser lida.

    A oferta já estava confirmada e sem preço; daí em diante, o monitor lê o preço na página.
    """
    from app.sources import ensure_store

    product = make_product(session, title="Cooktop Dako Select", brand="Dako")
    leroy = ensure_store(session, LEROY_LINK, "Leroy Merlin")
    session.commit()
    make_offer(session, product, slug=leroy.slug, price=None, status=MatchStatus.confirmed,
               url=LEROY_LINK)  # fmt: skip
    link_preview(monkeypatch, LEROY_LINK)  # a loja vem do banco, pelo endereço
    client.post(f"/products/{product.id}/links", data={"url": LEROY_LINK})
    session.refresh(leroy)
    assert leroy.adapter == "generic_jsonld"
    assert len(session.exec(select(Offer)).all()) == 1


def test_link_of_a_store_that_blocks_keeps_the_price_from_search(client, session, monkeypatch):
    """Link colado de loja que bloqueia mantém a loja com o preço vindo da busca."""
    product = make_product(session, title="Cooktop Dako Select", brand="Dako")
    url = "https://www.magazineluiza.com.br/cooktop-dako-select/p/dk40ahc5j6/"
    data = ProductData(title="Cooktop dako select", url=url, store_domain="magazineluiza.com.br")
    magalu = store(session, "magalu")
    monkeypatch.setattr(
        adding, "preview",
        lambda s, u: PreviewResult(data=data, store=None, price_from_search=True),
    )  # fmt: skip
    client.post(f"/products/{product.id}/links", data={"url": url})
    session.refresh(magalu)
    assert magalu.adapter == "google_shopping"
    assert session.exec(select(Offer)).one().last_price is None


def test_confirmed_offer_without_price_says_it_waits_for_google(client, session):
    """Oferta confirmada sem preço avisa que espera o preço do Google."""
    product = make_product(session)
    make_offer(session, product, slug="magalu", price=None, status=MatchStatus.confirmed)
    page = client.get(f"/products/{product.id}").text
    assert "sem preço no Google" in page
    assert "confirmada" not in page


def test_offer_priced_by_its_link_in_google_says_so(client, session):
    """Oferta com preço vindo do link na busca do Google mostra essa origem."""
    product = make_product(session)
    make_offer(session, product, slug="magalu", status=MatchStatus.confirmed,
               price_source="google")  # fmt: skip
    assert "via busca do Google" in client.get(f"/products/{product.id}").text
