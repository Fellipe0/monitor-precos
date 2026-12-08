"""Mercado Livre pela API oficial: busca de ofertas e preço atual de um anúncio.

O refresh token do ML vale uma vez só: cada renovação devolve outro, salvo em
data/ml_token.json. Sem credenciais a fonte fica desligada e as páginas são lidas pelo
leitor genérico.
"""

import json
import logging
import re
import threading
import time

import httpx
from sqlmodel import Session

from app.config import settings
from app.money import parse_price
from app.sources import generic_jsonld
from app.sources.base import Candidate, ProductData, SourceDisabled

log = logging.getLogger(__name__)

API = "https://api.mercadolibre.com"
DOMAIN = "mercadolivre.com.br"
GOOD_POWER_SELLER = {"platinum", "gold"}

_lock = threading.Lock()
_token: dict = {"access_token": None, "expires_at": 0.0}


def _token_file():
    """Arquivo onde fica o refresh token renovado.

    Returns:
        O caminho de ml_token.json na pasta de dados.
    """
    return settings.data_dir / "ml_token.json"


def _stored_refresh_token() -> str:
    """Refresh token mais recente: o do arquivo, senão o do .env.

    Returns:
        O refresh token ("" se não houver nenhum).
    """
    try:
        return json.loads(_token_file().read_text(encoding="utf-8"))["refresh_token"]
    except (FileNotFoundError, KeyError, ValueError):
        return settings.ml_refresh_token


def enabled() -> bool:
    """Diz se a API do Mercado Livre está configurada.

    Returns:
        True com Client ID, Client Secret e refresh token.
    """
    return bool(settings.ml_client_id and settings.ml_client_secret and _stored_refresh_token())


def readable() -> bool:
    """Diz se o app pode ler os anúncios do Mercado Livre.

    Sem API o ML manda para verificação de conta (bloqueio): o preço vem da busca.

    Returns:
        True se a API está configurada.
    """
    return enabled()


def _client() -> httpx.Client:
    """Cliente HTTP para a API do Mercado Livre.

    Returns:
        O cliente, com timeout e aceitando JSON.
    """
    return httpx.Client(timeout=20, headers={"Accept": "application/json"})


def _access_token(client: httpx.Client) -> str:
    """Token de acesso válido, renovado quando falta menos de 5 minutos.

    Cada renovação devolve um refresh token novo, que é salvo no arquivo.

    Args:
        client: Cliente HTTP.

    Returns:
        O token de acesso.

    Raises:
        SourceDisabled: O Mercado Livre recusou o refresh token.
        httpx.HTTPStatusError: Outra falha da API ao renovar.
    """
    with _lock:
        if _token["access_token"] and _token["expires_at"] - 300 > time.time():
            return _token["access_token"]
        refresh = _stored_refresh_token()
        response = client.post(
            f"{API}/oauth/token",
            data={  # no corpo, nunca na querystring (iria parar em logs)
                "grant_type": "refresh_token",
                "client_id": settings.ml_client_id,
                "client_secret": settings.ml_client_secret,
                "refresh_token": refresh,
            },
        )
        if response.status_code in (400, 401, 403):
            raise SourceDisabled(
                "O Mercado Livre recusou o refresh token; gere outro (ver README)."
            )
        response.raise_for_status()
        body = response.json()
        _token["access_token"] = body["access_token"]
        _token["expires_at"] = time.time() + float(body.get("expires_in", 21600))
        new_refresh = body.get("refresh_token")
        if new_refresh and new_refresh != refresh:
            _token_file().parent.mkdir(parents=True, exist_ok=True)
            _token_file().write_text(json.dumps({"refresh_token": new_refresh}), encoding="utf-8")
        return _token["access_token"]


def _get(client: httpx.Client, path: str, params: dict | None = None) -> httpx.Response:
    """GET autenticado na API; com 401, renova o token e tenta mais uma vez.

    Args:
        client: Cliente HTTP.
        path: Caminho na API (ex.: "/items/MLB123").
        params: Parâmetros da querystring.

    Returns:
        A resposta da API.
    """
    for attempt in (1, 2):
        token = _access_token(client)
        response = client.get(
            f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"}
        )
        if response.status_code != 401 or attempt == 2:
            return response
        _token["access_token"] = None  # token expirou antes da hora: renova e tenta de novo
    return response


def _reputation_ok(item: dict) -> bool:
    """Diz se o vendedor do anúncio tem reputação suficiente.

    Loja oficial e MercadoLíder platinum/gold sempre passam; os outros precisam do nível
    mínimo configurado.

    Args:
        item: Anúncio da busca.

    Returns:
        True se o anúncio pode entrar.
    """
    if item.get("official_store_id"):
        return True
    reputation = (item.get("seller") or {}).get("seller_reputation") or {}
    if reputation.get("power_seller_status") in GOOD_POWER_SELLER:
        return True
    level = str(reputation.get("level_id") or "")  # ex.: "5_green"
    return level[:1].isdigit() and int(level[0]) >= settings.ml_min_reputation_level


def search(session: Session, query: str, choose=None) -> list[Candidate]:
    """Busca anúncios novos de vendedores bem avaliados no Mercado Livre.

    Args:
        session: Sessão do banco (mesma assinatura das outras fontes).
        query: Termos da busca.
        choose: Escolha de produto do Google Shopping; aqui não se aplica.

    Returns:
        Os anúncios encontrados (vazio se o ML recusar a busca com 403).

    Raises:
        SourceDisabled: Credenciais do Mercado Livre não configuradas.
        httpx.HTTPStatusError: A API respondeu com outro erro.
    """
    if not enabled():
        raise SourceDisabled("Credenciais do Mercado Livre não configuradas")
    with _client() as client:
        response = _get(client, "/sites/MLB/search", {"q": query, "limit": 30})
    if response.status_code == 403:
        log.warning("O Mercado Livre recusou a busca (HTTP 403); fonte ignorada nesta rodada.")
        return []
    response.raise_for_status()
    candidates = []
    for item in response.json().get("results", []):
        if item.get("condition") != "new" or not _reputation_ok(item):
            continue
        candidates.append(
            Candidate(
                title=item.get("title", ""),
                price=parse_price(item.get("price")),
                store_domain=DOMAIN,
                url=item["permalink"],
                thumbnail=item.get("thumbnail"),
                source="mercadolivre",
                seller_name=(item.get("seller") or {}).get("nickname"),
            )
        )
    return candidates


def _attribute(item: dict, key: str) -> str | None:
    """Valor de um atributo do anúncio ou produto (BRAND, MODEL, GTIN...).

    Args:
        item: Anúncio ou produto da API.
        key: Id do atributo.

    Returns:
        O valor, ou None.
    """
    for attribute in item.get("attributes") or []:
        if attribute.get("id") == key:
            return attribute.get("value_name")
    return None


def fetch(url: str) -> ProductData | None:
    """Preço atual pela API, sem raspar a página.

    Entende links de catálogo (/p/MLB...) e de anúncio (MLB-123...).

    Args:
        url: Link do produto no Mercado Livre.

    Returns:
        Os dados do produto, ou None para o app ler a página.
    """
    if not enabled():
        return None
    catalog = re.search(r"/p/(MLB\d+)", url)
    item_match = re.search(r"MLB-?(\d{6,})", url)
    try:
        with _client() as client:
            if catalog:
                response = _get(client, f"/products/{catalog.group(1)}")
                if response.status_code != 200:
                    return None
                product = response.json()
                winner = product.get("buy_box_winner") or {}
                pictures = product.get("pictures") or [{}]
                return ProductData(
                    title=product.get("name", ""),
                    url=url,
                    store_domain=DOMAIN,
                    brand=_attribute(product, "BRAND"),
                    model=_attribute(product, "MODEL"),
                    gtin=_attribute(product, "GTIN"),
                    image_url=pictures[0].get("url"),
                    price_cash=parse_price(winner.get("price")),
                    in_stock=bool(winner),
                    condition=winner.get("condition") or "new",
                )
            if not item_match:
                return None
            response = _get(client, f"/items/MLB{item_match.group(1)}")
    except (httpx.HTTPError, SourceDisabled) as exc:
        log.info("API do ML indisponível para %s (%s); lendo a página", url, exc)
        return None
    if response.status_code != 200:
        return None
    item = response.json()
    pictures = item.get("pictures") or [{}]
    return ProductData(
        title=item.get("title", ""),
        url=url,
        store_domain=DOMAIN,
        brand=_attribute(item, "BRAND"),
        model=_attribute(item, "MODEL"),
        gtin=_attribute(item, "GTIN"),
        image_url=pictures[0].get("secure_url") or item.get("thumbnail"),
        price_cash=parse_price(item.get("price")),
        in_stock=item.get("status") == "active" and (item.get("available_quantity") or 0) > 0,
        condition=item.get("condition") or "new",
    )


def parse(html: str, url: str) -> ProductData:
    """Lê a página do Mercado Livre com o leitor genérico.

    Args:
        html: HTML da página.
        url: Endereço da página.

    Returns:
        Os dados do produto.

    Raises:
        ParseError: A página não tem dados de produto.
    """
    return generic_jsonld.parse(html, url)
