"""Dinheiro: leitura de preços (formato schema.org ou texto BR) e formatação em BRL."""

import re
from decimal import Decimal, InvalidOperation

CENTS = Decimal("0.01")


def parse_price(value: object) -> Decimal | None:
    """Converte 1299.9, "1299.90" (schema.org) ou "R$ 1.299,90" (texto BR) em Decimal."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float | Decimal):
        number = Decimal(str(value))
    else:
        raw = str(value)
        text = re.sub(r"[^\d,.]", "", raw)
        if not re.search(r"\d", text):
            return None
        if "," in text:  # formato BR: ponto é milhar, vírgula é decimal
            text = text.replace(".", "").replace(",", ".")
        elif text.count(".") > 1 or ("R$" in raw and re.fullmatch(r"\d{1,3}(\.\d{3})+", text)):
            text = text.replace(".", "")  # "1.299.000" ou "R$ 1.299": pontos de milhar
        # um ponto só, sem "R$": separador decimal (padrão schema.org)
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
    if not number.is_finite() or number <= 0:
        return None
    return number.quantize(CENTS)


def brl(value: Decimal | float | int | None) -> str:
    """Decimal("1299.9") -> "R$ 1.299,90"."""
    if value is None:
        return "—"
    text = f"{Decimal(str(value)).quantize(CENTS):,.2f}"
    return "R$ " + text.translate(str.maketrans({",": ".", ".": ","}))
