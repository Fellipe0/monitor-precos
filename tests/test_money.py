"""Testes da leitura de preços e da formatação em reais (app/money.py)."""

from decimal import Decimal

import pytest

from app.money import brl, parse_price


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("R$ 1.299,90", "1299.90"),
        ("R$\xa0899,00", "899.00"),
        ("1299.90", "1299.90"),  # schema.org: ponto decimal
        (1299.9, "1299.90"),
        (Decimal("10"), "10.00"),
        ("1.299.000", "1299000.00"),
        ("R$ 1.299", "1299.00"),  # texto BR sem centavos
        ("89,9", "89.90"),
        ("1299", "1299.00"),
        ("", None),
        ("grátis", None),
        (0, None),
        (True, None),
        (None, None),
    ],
)
def test_parse_price(raw, expected):
    """Preços em texto BR, schema.org ou número viram Decimal; lixo vira None."""
    assert parse_price(raw) == (Decimal(expected) if expected else None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1299.9"), "R$ 1.299,90"),
        (Decimal("0.5"), "R$ 0,50"),
        (Decimal("1234567.891"), "R$ 1.234.567,89"),
        (None, "—"),
    ],
)
def test_brl(value, expected):
    """Valores viram texto em reais com milhar e duas casas; None vira traço."""
    assert brl(value) == expected
