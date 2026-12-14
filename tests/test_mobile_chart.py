"""O gráfico do celular é o mesmo do PC.

tests/fixtures/mobile/chart.json guarda o que o PC desenha (history.chart, tamanho do
celular) para alguns históricos, e mobile/test/chart.test.js confere que o app do
celular desenha igual. Se o gráfico do PC mudar, este teste falha: rode com
REGRAVAR_GRAFICO=1 para regravar o arquivo e ajuste o celular até o teste de lá passar.
"""

import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.models import Offer
from app.services import history, pricing

FIXTURE = Path(__file__).parent / "fixtures" / "mobile" / "chart.json"

CASES = {
    "subida_e_queda": [
        ("2026-11-01", "3599.00", "3450.00"),
        ("2026-11-02", "3580.50", "3399.90"),
        ("2026-11-03", "3571.20", None),
        ("2026-11-04", "3560.00", "3299.00"),
        ("2026-11-05", "3555.10", "3349.00"),
        ("2026-11-06", "3550.00", "3127.08"),
    ],
    "um_dia": [("2026-12-01", "420.85", "420.85")],
    "precos_iguais": [("2026-12-01", "100.00", "100.00"), ("2026-12-02", "100.00", "100.00")],
    "rotulos_perto": [
        ("2026-12-01", "2191.36", "2554.00"),
        ("2026-12-02", "2191.36", "2200.00"),
        ("2026-12-03", "2195.00", "2199.00"),
    ],
}


def _pc_chart(points):
    """Desenha o gráfico estreito do PC e guarda só o que o celular compara.

    Args:
        points: Lista de (data, valor médio, preço da loja mais barata ou "").

    Returns:
        Linhas, grade, rótulos e medidas do gráfico.
    """
    best = Offer(id=1, product_id=1, store_id=1, url="https://x", title="x")
    days = [
        pricing.Day(
            date.fromisoformat(d),
            {1: Decimal(b)} if b else {},
            Decimal(avg),
            Decimal(avg),
        )
        for d, avg, b in points
    ]
    chart = history.chart(days, best, "Kabum", "narrow")
    return {
        "series": [
            {"key": s["key"], "name": s["name"], "path": s["path"], "end": s["end"]}
            for s in chart["series"]
        ],
        "ticks": chart["ticks"],
        "x_labels": chart["x_labels"],
        "box": [chart["width"], chart["height"], chart["left"], chart["right"], chart["top"],
                chart["bottom"]],
    }  # fmt: skip


# "Por loja": (data, valor médio, preço de cada loja ou ""), lojas na ordem das linhas.
STORE_CASES = {
    "por_loja": (
        ["maxmilhas", "123Milhas", "Azul"],
        [
            ("2026-12-01", "30000.00", ("23500", "26500", "47772")),
            ("2026-12-02", "28000.00", ("22100", "", "48100")),
            ("2026-12-03", "27000.00", ("21748", "25578", "47772")),
        ],
    ),
}


def _pc_store_chart(names: list[str], points: list[tuple]) -> dict:
    """Desenha o gráfico estreito "Por loja" do PC e guarda só o que o celular compara.

    Args:
        names: Lojas, na ordem das linhas.
        points: Lista de (data, valor médio, preço de cada loja ou "").

    Returns:
        Linhas, grade, rótulos e medidas do gráfico.
    """
    days = [
        pricing.Day(date.fromisoformat(d), {}, Decimal(avg), Decimal(avg)) for d, avg, _ in points
    ]
    extra = [
        {"key": f"s{i}", "name": name,
         "values": [Decimal(p[2][i - 1]) if p[2][i - 1] else None for p in points]}
        for i, name in enumerate(names, start=1)
    ]  # fmt: skip
    chart = history.chart(days, None, None, "narrow", extra=extra, best_line=False)
    return {
        "series": [
            {"key": s["key"], "name": s["name"], "path": s["path"], "end": s["end"]}
            for s in chart["series"]
        ],
        "ticks": chart["ticks"],
        "x_labels": chart["x_labels"],
        "box": [chart["width"], chart["height"], chart["left"], chart["right"], chart["top"],
                chart["bottom"]],
    }  # fmt: skip


def test_phone_chart_fixture_is_what_the_pc_draws():
    """O gráfico de referência do celular é o mesmo que o PC desenha."""
    expected = {
        name: {
            "history": [{"d": d, "avg": avg, "best": b} for d, avg, b in points],
            "pc": _pc_chart(points),
        }
        for name, points in CASES.items()
    } | {
        name: {
            "stores": names,
            "history": [
                {"d": d, "avg": avg, "best": None, "s": [p or None for p in prices]}
                for d, avg, prices in points
            ],
            "pc": _pc_store_chart(names, points),
        }
        for name, (names, points) in STORE_CASES.items()
    }
    if os.environ.get("REGRAVAR_GRAFICO"):
        FIXTURE.write_text(json.dumps(expected, ensure_ascii=False, indent=1) + "\n", "utf-8")
    assert json.loads(FIXTURE.read_text("utf-8")) == expected
