"""Baixa de novo as páginas reais de exemplo.

Rodar à mão quando uma loja mudar o layout. Lê os links de
tests/fixtures/html/real/urls.txt (um por linha, # comenta), baixa cada um com o mesmo
fetcher do app (httpx, Playwright se bloquear) e salva em
tests/fixtures/html/real/<domínio>__<n>.html. Mostra o que o leitor genérico extraiu.

    uv run python scripts/refresh_fixtures.py
"""

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from selectolax.lexbor import LexborHTMLParser  # noqa: E402

from app.db import STORES  # noqa: E402
from app.sources import domain_matches, domain_of, get_adapter  # noqa: E402
from app.sources.fetcher import FetchError, fetch  # noqa: E402
from app.sources.stores import amazon  # noqa: E402

REAL = ROOT / "tests" / "fixtures" / "html" / "real"
# Só o que os leitores usam: Open Graph, JSON-LD, microdata, o <h1> e os campos da Amazon. O resto
# da página (texto, layout e tokens da loja) não vai para o repositório.
LD_JSON = "script[type='application/ld+json']"
HEAD = f"title, meta[charset], meta[property], link[rel=canonical], {LD_JSON}"
BODY = ", ".join(
    ("h1", "[itemscope]", "#productTitle", "#availability", "#bylineInfo", "#landingImage")
    + ("#sellerProfileTriggerId",)
    + amazon.PRICE_INPUTS
    + tuple(selector.split()[0] for selector in amazon.PRICE_TEXT)
)
TEXT_KEYS = ("description", "review")


def _without_store_text(value):
    """JSON-LD sem a descrição e as avaliações: texto da loja que nenhum leitor usa.

    Args:
        value: Valor do JSON-LD (dict, lista ou valor simples).

    Returns:
        O mesmo valor sem as chaves de TEXT_KEYS, em qualquer nível.
    """
    if isinstance(value, dict):
        return {k: _without_store_text(v) for k, v in value.items() if k not in TEXT_KEYS}
    if isinstance(value, list):
        return [_without_store_text(v) for v in value]
    return value


def _ld_json(text: str) -> str:
    """Reescreve um bloco JSON-LD sem o texto da loja.

    Args:
        text: Conteúdo do <script type="application/ld+json">.

    Returns:
        O <script> reescrito; JSON quebrado fica como veio (o leitor também precisa
        lidar com ele).
    """
    try:
        data = _without_store_text(json.loads(text))
    except ValueError:  # JSON quebrado fica como veio: o leitor também precisa lidar com ele
        return f'<script type="application/ld+json">{text}</script>'
    body = json.dumps(data, ensure_ascii=False, indent=2)
    return f'<script type="application/ld+json">{body}</script>'


def trim(html: str) -> str:
    """Reduz a página ao que os leitores usam.

    Fica Open Graph, JSON-LD, microdata, o <h1> e os campos da Amazon; o resto (texto,
    layout e tokens da loja) não vai para o repositório.

    Args:
        html: Página inteira.

    Returns:
        Um HTML pequeno só com os trechos usados.
    """
    tree = LexborHTMLParser(html)

    def outer(selectors: str) -> str:
        """HTML dos nós que casam com os seletores, sem repetir os que estão dentro de outro.

        Args:
            selectors: Seletores CSS separados por vírgula.

        Returns:
            O HTML dos nós, um por linha.
        """
        nodes = tree.css(selectors)
        ids = {node.mem_id for node in nodes}
        kept = []
        for node in nodes:  # o que está dentro de outro nó guardado já vai junto com ele
            parent = node.parent
            while parent is not None and parent.mem_id not in ids:
                parent = parent.parent
            if parent is None:
                kept.append(_ld_json(node.text()) if node.tag == "script" else node.html)
        return "\n".join(kept)

    return f"<html><head>\n{outer(HEAD)}\n</head><body>\n{outer(BODY)}\n</body></html>\n"


def adapter_for(domain: str) -> str:
    """Leitor usado para o domínio, como nas lojas aprovadas do app.

    Args:
        domain: Domínio da página.

    Returns:
        O nome do adapter ("generic_jsonld" se a loja não está na lista).
    """
    return next((a for _, _, d, a in STORES if domain_matches(domain, d)), "generic_jsonld")


def main() -> int:
    """Baixa, reduz e salva cada página de urls.txt, mostrando o que o leitor extraiu.

    Returns:
        0 se tudo deu certo; 1 se alguma página falhou ao baixar ou ao ser lida.
    """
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
        page = trim(result.html)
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
