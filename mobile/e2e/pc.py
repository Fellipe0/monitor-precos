"""O app do PC de verdade (FastAPI + sincronização) para o teste de ponta a ponta.

Banco novo numa pasta temporária, com dois produtos, e o celular falando com um relay local.
Rodar de novo na mesma pasta é o PC sendo ligado outra vez: o banco continua como estava.
Uso: python e2e/pc.py <pasta> <porta> <relay ws://...> <url do app do celular>
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

folder, port, relay, app_url = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
folder.mkdir(parents=True, exist_ok=True)

from app.config import settings  # noqa: E402

settings.data_dir = folder
settings.database_url = f"sqlite:///{(folder / 'monitor.db').as_posix()}"
settings.mobile_relays = [relay]
settings.mobile_app_url = app_url
settings.mobile_stun_servers = []
settings.app_port = port

from app import db  # noqa: E402

db.engine = db.make_engine(settings.database_url)

from alembic import command  # noqa: E402
from sqlmodel import select  # noqa: E402

from app.models import (  # noqa: E402
    Flight,
    FlightQuote,
    MatchStatus,
    Offer,
    PriceSnapshot,
    Product,
    ProductStatus,
    SerpApiKey,
    Store,
)

command.upgrade(db.alembic_config(), "head")
now = datetime.now(UTC)
# O agendador acha que acabou de verificar: nada de buscar preços na internet durante o teste.
(folder / "scheduler_state.json").write_text(
    json.dumps({"check_all": now.isoformat(), "weekly_rediscovery": now.isoformat()})
)


def _seed() -> None:
    """Semeia o banco na primeira vez.

    Lojas (uma bloqueada), chave de mentira, dois produtos com histórico, dois na lixeira e
    um voo com preço e histórico.
    """
    with db.new_session() as session:
        if session.exec(select(Product)).first() is not None:
            return  # PC ligado de novo: o banco continua como estava
        db.seed_stores(session)
        session.add(SerpApiKey(key="e2e-sem-uso"))  # sem chave o app abre a janela que pede uma
        # 2ª chave: 46 vagas, para caber o voo do PC e o cadastrado no celular (11 vagas cada)
        session.add(SerpApiKey(key="e2e-sem-uso-2"))
        stores = {s.slug: s.id for s in session.exec(select(Store)).all()}
        for title, ref, prices in [
            ("Lava-louças 14 serviços", "3599.00", {"kabum": "3299.00", "amazon": "3450.00"}),
            ("Cooktop de indução 4 bocas", "1850.00", {"kabum": "1899.90"}),
        ]:
            product = Product(title=title, source_url="https://www.kabum.com.br/p/1",
                              reference_price=Decimal(ref))  # fmt: skip
            session.add(product)
            session.commit()
            for slug, price in prices.items():
                offer = Offer(product_id=product.id, store_id=stores[slug],
                              url=f"https://www.{slug}.com.br/{product.id}", title=title,
                              match_status=MatchStatus.confirmed, last_price=Decimal(price),
                              last_checked_at=now)  # fmt: skip
                session.add(offer)
                session.commit()
                for days in (3, 2, 1, 0):
                    session.add(PriceSnapshot(offer_id=offer.id, price_cash=Decimal(price),
                                              captured_at=now - timedelta(days=days)))  # fmt: skip
                session.commit()
        session.add(
            Product(
                title="Mouse velho",
                source_url="https://www.kabum.com.br/p/3",
                status=ProductStatus.trashed,
                trashed_at=now - timedelta(days=1),
            )
        )
        session.add(
            Product(
                title="Fone antigo",
                source_url="https://www.kabum.com.br/p/2",
                status=ProductStatus.trashed,
                trashed_at=now - timedelta(days=2),
            )
        )
        blocked = session.exec(select(Store).where(Store.slug == "magalu")).one()
        blocked.enabled = False
        session.add(blocked)
        flight = Flight(
            origin="GIG,SDU",
            origin_name="Rio de Janeiro",
            destination="SSA",
            destination_name="Salvador",
            outbound_date=(now + timedelta(days=60)).date(),
            reference_price=Decimal("900.00"),
            last_price=Decimal("780.00"),
            typical_price_low=Decimal("750"),
            typical_price_high=Decimal("1100"),
            price_level="low",
            last_checked_at=now,
            google_flights_url="https://www.google.com/travel/flights?tfs=e2e",
        )
        session.add(flight)
        session.commit()
        option = {
            "airline": "GOL",
            "numbers": "G3 1234",
            "departure": "07:10",
            "arrival": "09:20",
            "route": "GIG → SSA",
            "duration": "2 h 10 min",
            "stops": 0,
            "price": "780",
        }
        for days, price in ((3, "950"), (2, "910"), (1, "860"), (0, "780")):
            session.add(
                FlightQuote(
                    flight_id=flight.id,
                    price=Decimal(price),
                    airline="GOL",
                    summary="GOL · direto",
                    options=json.dumps([option]),
                    captured_at=now - timedelta(days=days),
                )
            )
        session.commit()


_seed()

# "Adicionar produto" pelo celular sem internet: a página da loja de teste é lida daqui.
from app.services import adding, discovery, flights  # noqa: E402
from app.services.preview import PreviewResult  # noqa: E402
from app.sources.base import ProductData  # noqa: E402

TEST_LINK = "https://www.kabum.com.br/produto/999/air-fryer-e2e"


def _fake_preview(session, url):
    """Prévia fixa da loja de teste, para adicionar produto sem internet.

    Args:
        session: Sessão do banco (não usada).
        url: Link enviado pelo celular.

    Returns:
        A prévia de R$ 399,90 na Kabum: um ventilador se o link for de ventilador, senão
        uma air fryer.
    """
    title = "Ventilador de teto" if "ventilador" in url else "Air fryer 5 litros"
    data = ProductData(title=title, url=url, store_domain="kabum.com.br",
                       price_cash=Decimal("399.90"))  # fmt: skip
    return PreviewResult(data=data, store=None)


adding.preview = _fake_preview
adding.validate_url = lambda url: None
discovery.run_reserved = lambda product_id: None  # sem buscar nas outras lojas (sem internet)
flights.check = lambda session, flight: None  # sem Google Voos (sem internet)

import uvicorn  # noqa: E402

from app.main import app  # noqa: E402

uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
