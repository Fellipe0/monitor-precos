"""Histórico de preços do produto.

Valor médio dia a dia, mudanças de preço por loja e o gráfico (valor médio × a loja
mais barata hoje).
"""

import math
from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import Session, col, select

from app.models import Offer, PriceSnapshot, Product, Store, utcnow
from app.money import brl
from app.services import pricing

PERIODS = {"7": ("7 dias", 7), "30": ("30 dias", 30), "all": ("Tudo", None)}

# Desenho do gráfico (unidades do viewBox do SVG): largura, altura, margens esquerda e direita.
# O estreito é para o celular: desenhado no tamanho da tela, o texto não fica minúsculo.
# Lojas com linha no gráfico "Por loja" (uma cor para cada em app.css: .key-s1 a .key-s8).
STORE_LINES = 8
LOWEST = "Menor preço do dia"
SIZES = {"wide": (720, 260, 76, 92), "narrow": (320, 220, 62, 88)}
TOP, BOTTOM = 16, 30


def _since(period: str) -> date | None:
    """Primeiro dia do período escolhido.

    Args:
        period: Chave de PERIODS ("7", "30" ou "all"); desconhecida vale "all".

    Returns:
        A data inicial, ou None para "Tudo".
    """
    days = PERIODS.get(period, PERIODS["all"])[1]
    return utcnow().date() - timedelta(days=days - 1) if days else None


def _short_brl(value: Decimal) -> str:
    """Valor em reais sem ",00" no fim, para os rótulos do gráfico.

    Args:
        value: Valor em reais.

    Returns:
        O texto curto.
    """
    return brl(value).removesuffix(",00")


def _nice_step(span: float) -> Decimal:
    """Passo "redondo" para ~3 linhas de grade: 1, 2, 2,5 ou 5 × 10^n.

    Args:
        span: Diferença entre o maior e o menor valor do gráfico.

    Returns:
        O passo entre as linhas de grade.
    """
    raw = max(span / 3, 0.01)
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return Decimal(str(factor * magnitude))
    return Decimal(str(10 * magnitude))


def chart(
    days: list[pricing.Day],
    best: Offer | None,
    best_name: str | None,
    size: str = "wide",
    extra: list[dict] | None = None,
    best_line: bool = True,
    lowest: bool = False,
) -> dict | None:
    """Monta o gráfico SVG: o valor médio e a loja mais barata hoje no mesmo eixo.

    A linha da loja mostra o preço que valia nela em cada dia. Linhas a mais (as lojas de um
    voo) entram no mesmo eixo e no detalhe de cada dia, sem rótulo no fim da linha.

    Args:
        days: Dias do histórico.
        best: Oferta mais barata hoje.
        best_name: Nome da loja dessa oferta.
        size: "wide" (PC) ou "narrow" (celular).
        extra: Linhas a mais: {"key", "name", "values"}, um valor (ou None) por dia.
        best_line: False tira a linha da loja mais barata (as linhas a mais já a mostram);
            o rótulo do fim passa para a 1ª linha a mais.
        lowest: True faz a linha "best" ser o menor preço de cada dia entre as lojas, e não o
            preço da oferta best.

    Returns:
        Medidas, linhas, grade, rótulos e pontos do gráfico; None sem dias para desenhar.
    """
    if not days:
        return None
    series = [
        {"key": "best", "name": best_name or "Loja mais barata",
         "values": [min(d.prices.values(), default=None) if lowest
                    else d.prices.get(best.id) if best else None for d in days]},
        {"key": "avg", "name": "Valor médio", "values": [d.reference for d in days]},
    ] + [dict(s) for s in extra or []]  # fmt: skip
    if not best_line:
        series = series[1:]
    labeled = {"best", "avg"} if best_line or not extra else {"avg", extra[0]["key"]}
    values = [v for s in series for v in s["values"] if v is not None]
    low, high = min(values), max(values)
    if low == high:
        low, high = low * Decimal("0.95"), high * Decimal("1.05")
    step = _nice_step(float(high - low))
    bottom = (low / step).to_integral_value(rounding="ROUND_FLOOR") * step
    top = (high / step).to_integral_value(rounding="ROUND_CEILING") * step
    width, height, left, right = SIZES[size]
    plot_w, plot_h = width - left - right, height - TOP - BOTTOM
    n = len(days)
    xs = [left + (i * plot_w / (n - 1) if n > 1 else plot_w / 2) for i in range(n)]

    def y(value: Decimal) -> float:
        """Posição vertical de um valor no gráfico.

        Args:
            value: Valor em reais.

        Returns:
            A coordenada y no viewBox.
        """
        return round(TOP + float((top - value) / (top - bottom)) * plot_h, 1)

    for s in series:
        parts, pen_down, end = [], False, None
        for x, value in zip(xs, s["values"], strict=True):
            if value is None:
                pen_down = False
                continue
            parts.append(f"{'L' if pen_down else 'M'}{x:.1f},{y(value)}")
            pen_down, end = True, {"x": round(x, 1), "y": y(value), "label": _short_brl(value)}
        if end is not None and s["key"] not in labeled:
            end["label"] = None
        s["path"], s["end"] = " ".join(parts), end
    ends = [s["end"] for s in series if s["end"] and s["end"]["label"]]
    if len(ends) == 2 and abs(ends[0]["y"] - ends[1]["y"]) < 14:  # rótulos não se encostam
        upper, lower = sorted(ends, key=lambda e: e["y"])
        upper["label_y"], lower["label_y"] = upper["y"] - 7, lower["y"] + 7
    for end in ends:
        end.setdefault("label_y", end["y"])

    ticks, value = [], bottom
    while value <= top:
        ticks.append({"y": y(value), "label": _short_brl(value)})
        value += step
    label_at = sorted({0, n // 2, n - 1})
    return {
        "size": size, "width": width, "height": height, "left": left, "right": width - right,
        "top": TOP, "bottom": height - BOTTOM, "series": series, "ticks": ticks,
        "x_labels": [{"x": round(xs[i], 1), "label": days[i].day.strftime("%d/%m")}
                     for i in label_at],
        "points": [
            {"x": round(xs[i], 1), "date": d.day.strftime("%d/%m/%Y"),
             "rows": [{"key": s["key"], "name": s["name"],
                       "value": brl(s["values"][i]) if s["values"][i] is not None else "—",
                       "y": y(s["values"][i]) if s["values"][i] is not None else None}
                      for s in series]}
            for i, d in enumerate(days)
        ],
    }  # fmt: skip


def price_changes(
    session: Session,
    product: Product,
    offers: list[Offer],
    stores: dict[int, Store],
    since: date | None,
) -> list[dict]:
    """Leituras em que o preço ou o estoque mudou, por oferta.

    As leituras de 6 em 6 horas repetem o preço; só as mudanças entram. O preço é o que a
    loja cobra; pack vem marcado com a quantidade.

    Args:
        session: Sessão do banco.
        product: Produto.
        offers: Ofertas a incluir.
        stores: Lojas por id.
        since: Primeiro dia do período; None para tudo.

    Returns:
        Linhas da mais recente para a mais antiga, com leitura, loja, oferta, variação
        em % e tamanho do pack.
    """
    rows = []
    for offer in offers:
        pack = pricing.pack_note(offer.title)
        previous = None
        for snap in session.exec(
            select(PriceSnapshot)
            .where(PriceSnapshot.offer_id == offer.id)
            .order_by(col(PriceSnapshot.captured_at), col(PriceSnapshot.id))
        ).all():
            changed = previous is None or (snap.price, snap.in_stock) != (
                previous.price,
                previous.in_stock,
            )
            if changed and (since is None or snap.captured_at.date() >= since):
                delta = None
                if previous is not None and previous.price != snap.price:
                    delta = ((snap.price / previous.price - 1) * 100).quantize(Decimal("0.1"))
                rows.append({"snapshot": snap, "store": stores[offer.store_id], "offer": offer,
                             "delta": delta, "pack": pack})  # fmt: skip
            previous = snap
    rows.sort(key=lambda r: r["snapshot"].captured_at, reverse=True)
    return rows


def _extremes(
    session: Session, product: Product, offers: list[Offer], stores: dict[int, Store]
) -> dict:
    """Menor e maior preço já visto, por unidade (pack de 3 = preço ÷ 3).

    Args:
        session: Sessão do banco.
        product: Produto.
        offers: Ofertas que contam.
        stores: Lojas por id.

    Returns:
        {"lowest": ..., "highest": ...}, cada um com preço, momento e loja, ou None.
    """
    snaps = session.exec(
        select(PriceSnapshot).where(
            col(PriceSnapshot.offer_id).in_([o.id for o in offers]), PriceSnapshot.in_stock
        )
    ).all()
    by_offer = {o.id: o for o in offers}
    prices = [(pricing.unit_price(by_offer[s.offer_id].title, s.price), s) for s in snaps]

    def pick(found: tuple | None) -> dict | None:
        """Formata um preço encontrado para a tela.

        Args:
            found: (preço por unidade, leitura), ou None.

        Returns:
            Preço, momento e loja; None se não houve leitura.
        """
        if found is None:
            return None
        price, snap = found
        return {"price": price, "when": snap.captured_at,
                "store": stores[by_offer[snap.offer_id].store_id].name}  # fmt: skip

    def key(found: tuple) -> tuple:
        """Ordena por preço e, no empate, pelo momento da leitura.

        Args:
            found: (preço por unidade, leitura).

        Returns:
            A chave de ordenação.
        """
        return found[0], found[1].captured_at

    return {
        "lowest": pick(min(prices, key=key, default=None)),
        "highest": pick(max(prices, key=key, default=None)),
    }


def best_offer(offers: list[Offer]) -> Offer | None:
    """A loja mais barata hoje (preço por unidade): a linha azul do gráfico.

    Args:
        offers: Ofertas que contam.

    Returns:
        A oferta mais barata com preço, ou None.
    """
    return min((o for o in offers if o.last_price is not None),
               key=lambda o: pricing.unit_price(o.title, o.last_price),
               default=None)  # fmt: skip


def store_lines(days: list, offers: list[Offer], names: dict[int, str]) -> list[dict]:
    """Uma linha por loja para o gráfico "Por loja", a mais barata hoje primeiro.

    Args:
        days: Dias do histórico (com prices: id da oferta → preço).
        offers: Ofertas que contam.
        names: Nome da loja de cada oferta (id da oferta → nome).

    Returns:
        Até STORE_LINES linhas {"key": "s1"…, "name", "values"}, um valor (ou None) por dia.
    """
    ranked = sorted(
        (o for o in offers if o.last_price is not None),
        key=lambda o: pricing.unit_price(o.title, o.last_price),
    )
    return [
        {"key": f"s{i}", "name": names[o.id], "values": [d.prices.get(o.id) for d in days]}
        for i, o in enumerate(ranked[:STORE_LINES], start=1)
    ]


def build(session: Session, product: Product, store_id: int | None, period: str) -> dict:
    """Tudo que a seção de histórico mostra, já filtrado pelo período.

    A loja filtra só a tabela de mudanças; o gráfico usa todas.

    Args:
        session: Sessão do banco.
        product: Produto.
        store_id: Loja escolhida no filtro; None para todas.
        period: Período escolhido ("7", "30" ou "all").

    Returns:
        Filtros, gráficos (largo e estreito), dias, mudanças de preço e extremos.
    """
    period = period if period in PERIODS else "all"
    since = _since(period)
    stores = {s.id: s for s in session.exec(select(Store)).all()}
    offers = pricing.valid_offers(session, product.id)
    best = best_offer(offers)
    days = [d for d in pricing.daily_history(session, product.id)
            if since is None or d.day >= since]  # fmt: skip
    site_offers = [o for o in offers if store_id is None or o.store_id == store_id]
    lines = store_lines(days, offers, {o.id: stores[o.store_id].name for o in offers})
    return {
        "period": period,
        "periods": {key: label for key, (label, _) in PERIODS.items()},
        "store_id": store_id,
        "store_options": sorted(
            {o.store_id: stores[o.store_id] for o in offers}.values(), key=lambda s: s.name
        ),
        "best_store": stores[best.store_id].name if best else None,
        "chart": chart(days, best, LOWEST, lowest=True),
        "chart_narrow": chart(days, best, LOWEST, "narrow", lowest=True),
        "store_chart": chart(days, None, None, extra=lines, best_line=False) if lines else None,
        "store_chart_narrow": (
            chart(days, None, None, "narrow", extra=lines, best_line=False) if lines else None
        ),
        "days": list(reversed(days)),
        "changes": price_changes(session, product, site_offers, stores, since),
        **_extremes(session, product, offers, stores),
    }
