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


def test_phone_chart_fixture_is_what_the_pc_draws():
    """O gráfico de referência do celular é o mesmo que o PC desenha."""
    expected = {
        name: {
            "history": [{"d": d, "avg": avg, "best": b} for d, avg, b in points],
            "pc": _pc_chart(points),
        }
        for name, points in CASES.items()
    }
    if os.environ.get("REGRAVAR_GRAFICO"):
        FIXTURE.write_text(json.dumps(expected, ensure_ascii=False, indent=1) + "\n", "utf-8")
    assert json.loads(FIXTURE.read_text("utf-8")) == expected
