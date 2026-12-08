"""Fontes de dados: escolha do adapter por loja e leitura de uma página de produto."""

import importlib
import re
from types import ModuleType
from urllib.parse import parse_qs, urlsplit, urlunsplit

from sqlmodel import Session, select

from app.models import Store
from app.sources import fetcher
from app.sources.base import PageReadingBlocked, ProductData


def domain_of(url: str) -> str:
    """Domínio do link, em minúsculas e sem "www.".

    Args:
        url: Link.

    Returns:
        O domínio ("" se o link não tiver host).
    """
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def domain_matches(host: str, domain: str) -> bool:
    """Diz se o host é o domínio ou um subdomínio dele.

    Args:
        host: Host do link.
        domain: Domínio da loja.

    Returns:
        True se o host é o domínio ou termina em "." + domínio.
    """
    host = host.lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


AMAZON_ASIN = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})", re.IGNORECASE)


def canonical_url(url: str) -> str:
    """Um link por produto: sem querystring e fragmento (rastreio).

    Link da Amazon vira https://www.amazon.com.br/dp/ASIN.

    Args:
        url: Link do produto.

    Returns:
        O link canônico.
    """
    parts = urlsplit(url)
    if domain_matches(parts.hostname or "", "amazon.com.br"):
        asin = AMAZON_ASIN.search(parts.path)
        if asin:
            return f"https://www.amazon.com.br/dp/{asin.group(1).upper()}"
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, "", ""))


# Telas de login/verificação que a loja mostra no lugar do produto, com o produto num parâmetro.
LOGIN_WALLS = {"mercadolivre.com.br": ("go", "confirmation_url"), "mercadolivre.com": ("go",)}
LOGIN_WALL_TARGET = "mercadolivre.com.br"


def unwrap_login_wall(url: str) -> str:
    """Tira o link do produto de trás da tela "verifique sua conta".

    O meli.la cai nessa tela. Só volta para a mesma loja; qualquer outro destino fica
    como estava.

    Args:
        url: Link final depois dos redirecionamentos.

    Returns:
        O link do produto, ou o próprio `url` se não for tela de login conhecida.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    params = parse_qs(parts.query)
    for domain, keys in LOGIN_WALLS.items():
        if not domain_matches(host, domain):
            continue
        for key in keys:
            for target in params.get(key, []):
                inner = urlsplit(target)
                if inner.scheme in ("http", "https") and domain_matches(
                    inner.hostname or "", LOGIN_WALL_TARGET
                ):
                    return target
    return url


# shortcut: sufixos de 2 níveis fixos (".com.br"…), sem a Public Suffix List; troque se
# aparecer site com outro sufixo composto.
SECOND_LEVEL = {"com", "net", "org", "gov", "edu", "ind", "art", "blog", "eco", "emp", "srv"}


def site_domain(url: str) -> str:
    """Domínio do site, sem subdomínio: "secure3.fastshop.com.br" → "fastshop.com.br".

    Args:
        url: Link.

    Returns:
        O domínio registrável (com sufixos como ".com.br" contando como um só).
    """
    labels = domain_of(url).split(".")
    keep = 3 if len(labels) >= 3 and labels[-2] in SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


def ensure_store(
    session: Session, url: str, name: str | None = None, adapter: str = "google_shopping"
) -> Store:
    """A loja do link; se ainda não existe, cadastra.

    Toda loja vale até o usuário bloquear. Loja achada só pela busca usa
    `google_shopping` (o app não abre o site dela); link colado pelo usuário usa
    `generic_jsonld` (a página é lida a cada verificação).

    Args:
        session: Sessão do banco.
        url: Link de um produto da loja.
        name: Nome da loja; padrão: o domínio.
        adapter: Leitor usado se a loja for criada agora.

    Returns:
        A loja existente ou a recém-criada.
    """
    store = find_store(session, url)
    if store is None:
        domain = site_domain(url)
        store = Store(
            slug=domain, name=(name or domain).strip()[:80], domain=domain, adapter=adapter
        )
        session.add(store)
        session.flush()
    return store


CODE_WORD = re.compile(r"^(mlb\d*|_?jm|p|\d{6,})$")


def title_from_url(url: str) -> str | None:
    """Nome do produto pelo próprio link, para lojas que não deixam ler a página.

    ".../cooktop-de-inducao-5-bocas-dako/p/dk40/..." → "Cooktop de inducao 5 bocas dako".

    Args:
        url: Link do produto.

    Returns:
        O nome, ou None se o link não tiver um trecho com pelo menos duas palavras.
    """
    segments = [s for s in urlsplit(url).path.split("/") if s.count("-") >= 2]
    if not segments:
        return None
    segment = max(segments, key=lambda s: s.count("-"))
    segment = re.sub(r"_\d{6,}$", "", segment)  # Leroy Merlin: "...-painel-touch_1572266843"
    words = [w for w in segment.split("-") if w]
    words = [w for w in words if not CODE_WORD.match(w.lower())]
    return " ".join(words).capitalize() if len(words) >= 2 else None


def find_store(session: Session, url: str) -> Store | None:
    """Acha a loja cadastrada do link.

    Args:
        session: Sessão do banco.
        url: Link.

    Returns:
        A loja cujo domínio casa com o link, ou None.
    """
    host = domain_of(url)
    for store in session.exec(select(Store)).all():
        if domain_matches(host, store.domain):
            return store
    return None


def get_adapter(name: str) -> ModuleType:
    """Carrega o módulo leitor pelo nome.

    Args:
        name: Nome do adapter (campo `adapter` da loja).

    Returns:
        O módulo de app.sources (genéricos) ou de app.sources.stores.
    """
    if name in ("generic_jsonld", "mercadolivre"):
        return importlib.import_module(f"app.sources.{name}")
    return importlib.import_module(f"app.sources.stores.{name}")


def page_readable(adapter_name: str) -> bool:
    """Diz se o app pode abrir as páginas da loja.

    Args:
        adapter_name: Nome do adapter da loja.

    Returns:
        False para lojas que bloqueiam leitura automática: o preço delas vem da busca.
    """
    readable = getattr(get_adapter(adapter_name), "readable", None)
    return readable() if readable else True


def load_product(url: str, adapter_name: str = "generic_jsonld") -> ProductData:
    """Dados atuais de um produto: API do adapter, se houver, senão a página.

    Args:
        url: Link do produto.
        adapter_name: Nome do adapter da loja.

    Returns:
        Os dados do produto.

    Raises:
        PageReadingBlocked: A loja bloqueia leitura automática.
        ParseError: A página não tem dados de produto.
    """
    if not page_readable(adapter_name):
        raise PageReadingBlocked("Esta loja bloqueia leitura automática; o preço vem da busca.")
    adapter = get_adapter(adapter_name)
    direct = getattr(adapter, "fetch", None)
    if direct is not None:
        data = direct(url)
        if data is not None:
            return data
    result = fetcher.fetch(url)
    return adapter.parse(result.html, result.final_url)
