"""Cria as lojas aprovadas no banco (idempotente). O app também roda isto ao subir.

uv run python scripts/seed_stores.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

if __name__ == "__main__":
    with db.new_session() as session:
        db.seed_stores(session)
    print("Lojas prontas:", ", ".join(slug for slug, *_ in db.STORES))
