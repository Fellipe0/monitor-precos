"""Gera app/data/airports.csv a partir da base pública do OurAirports.

Fica só aeroporto médio ou grande com voo comercial e código IATA. Rode de vez em quando
(`uv run python scripts/refresh_airports.py`) e confira o diff antes do commit.
"""

import csv
import io
import sys
from pathlib import Path

import httpx

SOURCE = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
TARGET = Path(__file__).resolve().parent.parent / "app" / "data" / "airports.csv"
SIZES = {"large_airport": "L", "medium_airport": "M"}


def rows(text: str) -> list[list[str]]:
    """Filtra a base do OurAirports.

    Args:
        text: O CSV inteiro do OurAirports.

    Returns:
        Uma linha por aeroporto: IATA, nome, cidade, país, porte (L/M) e palavras-chave.
    """
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        code = r["iata_code"]
        if r["type"] not in SIZES or r["scheduled_service"] != "yes":
            continue
        if len(code) != 3 or not (code.isalpha() and code.isupper()):
            continue
        out.append(
            [code, r["name"], r["municipality"], r["iso_country"], SIZES[r["type"]],
             r["keywords"][:120]]
        )  # fmt: skip
    return sorted(out)


def main() -> None:
    """Baixa a base e grava o CSV do app."""
    response = httpx.get(SOURCE, timeout=60, follow_redirects=True)
    response.raise_for_status()
    data = rows(response.text)
    with TARGET.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["iata", "name", "city", "country", "size", "keywords"])
        writer.writerows(data)
    print(f"{len(data)} aeroportos em {TARGET}", file=sys.stderr)


if __name__ == "__main__":
    main()
