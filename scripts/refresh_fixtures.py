"""Baixa de novo as páginas reais de exemplo (rodar à mão quando uma loja mudar o layout).

Lê os links de tests/fixtures/html/real/urls.txt (um por linha, # comenta), baixa cada um com o
mesmo fetcher do app (httpx, Playwright se bloquear) e salva em
tests/fixtures/html/real/<domínio>__<n>.html. Mostra o que o leitor genérico extraiu.

    uv run python scripts/refresh_fixtures.py
"""

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import re  # noqa: E402

from app.db import STORES  # noqa: E402
from app.sources import domain_matches, domain_of, get_adapter  # noqa: E402
from app.sources.fetcher import FetchError, fetch  # noqa: E402

REAL = ROOT / "tests" / "fixtures" / "html" / "real"
# Scripts e estilos não entram nos dados lidos; tirar deixa as fixtures ~10x menores.
JUNK = re.compile(
    r"<script(?![^>]*ld\+json)[^>]*>.*?</script>|<style[^>]*>.*?</style>|<svg.*?</svg>",
    re.DOTALL | re.IGNORECASE,
)


def adapter_for(domain: str) -> str:
    return next((a for _, _, d, a in STORES if domain_matches(domain, d)), "generic_jsonld")


def main() -> int:
    urls = [
        line.strip()
        for line in (REAL / "urls.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    seen: Counter[str] = Counter()
    failures = 0
    for url in urls:
        domain = domain_of(url)
        seen[domain] += 1
        try:
            result = fetch(url)
        except FetchError as exc:
            print(f"FALHOU  {url}\n        {exc}")
            failures += 1
            continue
        target = REAL / f"{domain}__{seen[domain]}.html"
        page = JUNK.sub("", result.html)
        target.write_text(page, encoding="utf-8")
        try:
            data = get_adapter(adapter_for(domain)).parse(page, result.final_url)
            summary = f"{data.title[:60]!r} preço={data.price_cash} estoque={data.in_stock}"
        except Exception as exc:
            summary = f"leitor genérico falhou: {exc}"
            failures += 1
        via = "navegador" if result.used_browser else "httpx"
        print(f"OK      {target.name} ({via}, {len(result.html) // 1024} KB)\n        {summary}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
