"""Cliente da SerpApi: chaves, cota do mês e a chamada comum a todos os engines.

Várias chaves (contas) podem ser cadastradas no app: a busca usa a primeira até acabar a cota
do mês (SERPAPI_MONTHLY_LIMIT por chave) e passa para a próxima. O contador de cada chave conta
+1 antes de cada chamada (na dúvida, sobra cota) e depois é acertado com o uso real da conta
(account.json, que não gasta busca). Google Shopping (serpapi_shopping) e Google Voos
(serpapi_flights) dividem a mesma cota.
"""

import logging
import re

import httpx
from sqlmodel import Session, col, delete, select

from app.config import settings
from app.models import ApiUsage, SerpApiKey, utcnow

log = logging.getLogger(__name__)

PROVIDER = "serpapi"
API_URL = "https://serpapi.com/search.json"
ACCOUNT_URL = "https://serpapi.com/account.json"
KEY_FORMAT = re.compile(r"[A-Za-z0-9_-]{16,128}")


class QuotaExceededError(Exception):
    """Todas as chaves da SerpApi chegaram ao limite de buscas do mês."""

    pass


class InvalidKeyError(ValueError):
    """Chave fora do formato, repetida ou recusada pela SerpApi. A mensagem vai para a tela."""


def keys(session: Session) -> list[SerpApiKey]:
    """Chaves da SerpApi na ordem de uso: a primeira cadastrada primeiro.

    Args:
        session: Sessão do banco.

    Returns:
        As chaves cadastradas.
    """
    return list(session.exec(select(SerpApiKey).order_by(SerpApiKey.id)).all())


def enabled(session: Session) -> bool:
    """Diz se há alguma chave da SerpApi cadastrada.

    Args:
        session: Sessão do banco.

    Returns:
        True com pelo menos uma chave.
    """
    return session.exec(select(SerpApiKey.id)).first() is not None


def monthly_limit(session: Session) -> int:
    """A cota do mês, que soma a de todas as chaves.

    Args:
        session: Sessão do banco.

    Returns:
        SERPAPI_MONTHLY_LIMIT × número de chaves.
    """
    return settings.serpapi_monthly_limit * len(keys(session))


def _client() -> httpx.Client:
    """Cliente HTTP para a SerpApi.

    Returns:
        O cliente, com timeout de 90 s: a busca do Google Voos pode demorar.
    """
    return httpx.Client(timeout=90)


def _usage(session: Session, key: SerpApiKey) -> ApiUsage:
    """Contagem do mês da chave (nova, ainda não gravada, se não existir).

    Args:
        session: Sessão do banco.
        key: Chave da SerpApi.

    Returns:
        A linha de uso deste mês.
    """
    year_month = utcnow().strftime("%Y-%m")
    provider = f"{PROVIDER}:{key.id}"
    usage = session.exec(
        select(ApiUsage).where(ApiUsage.provider == provider, ApiUsage.year_month == year_month)
    ).first()
    return usage or ApiUsage(provider=provider, year_month=year_month, count=0)


def _set_usage(session: Session, key: SerpApiKey, count: int) -> None:
    """Grava o uso do mês da chave.

    Args:
        session: Sessão do banco.
        key: Chave da SerpApi.
        count: Buscas usadas no mês.
    """
    usage = _usage(session, key)
    usage.count = count
    session.add(usage)
    session.commit()


def usage_this_month(session: Session) -> int:
    """Buscas usadas no mês, somando todas as chaves.

    Args:
        session: Sessão do banco.

    Returns:
        O total de buscas.
    """
    return sum(_usage(session, key).count for key in keys(session))


def key_status(session: Session) -> list[dict]:
    """Cada chave com o uso do mês e a situação: em uso, esgotada ou na fila.

    Args:
        session: Sessão do banco.

    Returns:
        Uma linha por chave: {"key", "used", "state"}.
    """
    rows, current = [], None
    for key in keys(session):
        used = _usage(session, key).count
        if used >= settings.serpapi_monthly_limit:
            state = "esgotada"
        elif current is None:
            state = current = "em uso"
        else:
            state = "na fila"
        rows.append({"key": key, "used": used, "state": state})
    return rows


def _consume_quota(session: Session) -> SerpApiKey:
    """Conta +1 na primeira chave com cota no mês e devolve essa chave.

    Args:
        session: Sessão do banco.

    Returns:
        A chave a usar na próxima chamada.

    Raises:
        QuotaExceededError: Nenhuma chave tem cota no mês.
    """
    for key in keys(session):
        usage = _usage(session, key)
        if usage.count < settings.serpapi_monthly_limit:
            usage.count += 1  # conta antes de chamar: na dúvida, sobra cota
            session.add(usage)
            session.commit()
            return key
    raise QuotaExceededError(
        f"Cota da SerpApi atingida ({usage_this_month(session)}/{monthly_limit(session)} no mês)."
    )


def call(session: Session, params: dict) -> dict:
    """Chama a SerpApi, passando para a próxima chave se a atual for recusada.

    Args:
        session: Sessão do banco.
        params: Parâmetros da busca (sem a chave).

    Returns:
        A resposta da API, ou {} se ela respondeu sem resultados.

    Raises:
        QuotaExceededError: Nenhuma chave tem cota no mês.
        httpx.HTTPStatusError: A API respondeu com outro erro.
    """
    while True:  # termina: cada volta usa uma chave com cota ou esgota uma
        key = _consume_quota(session)
        with _client() as client:
            response = client.get(API_URL, params={**params, "api_key": key.key})
        if response.status_code in (401, 429):
            # 429: a conta desta chave acabou as buscas do mês; 401: chave recusada.
            log.warning(
                "SerpApi recusou a chave terminada em %s (HTTP %s): passando para a próxima.",
                key.key[-4:],
                response.status_code,
            )
            _set_usage(session, key, settings.serpapi_monthly_limit)
            continue
        response.raise_for_status()
        data = response.json()
        meta = data.get("search_metadata") or {}
        # o id abre a busca depois no histórico da SerpApi, de graça (sem a chave no log)
        log.info(
            "SerpApi %s: busca %s (%s), campos: %s",
            params.get("engine"),
            meta.get("id", "?"),
            meta.get("status", "?"),
            ", ".join(sorted(data)),
        )
        if data.get("error"):
            log.info("SerpApi respondeu sem resultados: %s", data["error"])
            return {}
        return data


def account_usage(api_key: str) -> int:
    """Buscas usadas no mês pela conta desta chave (account.json não gasta busca).

    Args:
        api_key: Chave da SerpApi.

    Returns:
        As buscas usadas; conta sem buscas restantes conta como no limite do app.

    Raises:
        httpx.HTTPError: Falha de rede ou chave recusada.
    """
    with _client() as client:
        response = client.get(ACCOUNT_URL, params={"api_key": api_key})
    response.raise_for_status()
    data = response.json()
    used = int(data["this_month_usage"])
    if data.get("total_searches_left") == 0:  # a conta acabou antes do limite do app
        used = max(used, settings.serpapi_monthly_limit)
    return used


def sync_usage(session: Session) -> int | None:
    """Acerta o contador de cada chave com o uso real da conta.

    Sem rede, fica a contagem local.

    Args:
        session: Sessão do banco.

    Returns:
        O total usado no mês, ou None se nenhuma chave pôde ser consultada.
    """
    synced = False
    for key in keys(session):
        try:
            _set_usage(session, key, account_usage(key.key))
            synced = True
        except Exception as exc:
            log.info("Não deu para ler o uso real da chave terminada em %s: %s", key.key[-4:], exc)
    return usage_this_month(session) if synced else None


def _check_key(session: Session, value: str, editing: SerpApiKey | None = None) -> tuple:
    """Confere a chave: formato, repetição e se a SerpApi aceita.

    Args:
        session: Sessão do banco.
        value: Chave colada pela pessoa.
        editing: Chave sendo trocada (pode repetir o próprio valor).

    Returns:
        (chave sem espaços, uso do mês); o uso é None quando não deu para consultar.

    Raises:
        InvalidKeyError: Chave fora do formato, repetida ou recusada pela SerpApi.
    """
    value = value.strip()
    if not KEY_FORMAT.fullmatch(value):
        raise InvalidKeyError("Isso não parece uma chave da SerpApi. Cole só a chave, sem espaços.")
    same = session.exec(select(SerpApiKey).where(SerpApiKey.key == value)).first()
    if same is not None and same is not editing:
        raise InvalidKeyError("Essa chave já está na lista.")
    try:
        return value, account_usage(value)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise InvalidKeyError(
                "A SerpApi recusou essa chave. Confira se copiou a chave inteira."
            ) from exc
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.info("Não deu para conferir a chave da SerpApi agora: %s", exc)
    return value, None


def add_key(session: Session, value: str) -> bool:
    """Cadastra a chave no fim da fila.

    Args:
        session: Sessão do banco.
        value: Chave colada pela pessoa.

    Returns:
        True se deu para conferir a chave na SerpApi.

    Raises:
        InvalidKeyError: Chave fora do formato, repetida ou recusada pela SerpApi.
    """
    value, used = _check_key(session, value)
    key = SerpApiKey(key=value)
    session.add(key)
    session.commit()
    session.refresh(key)
    if used is not None:
        _set_usage(session, key, used)
    return used is not None


def replace_key(session: Session, key: SerpApiKey, value: str) -> bool:
    """Troca a chave mantendo o lugar na fila.

    Args:
        session: Sessão do banco.
        key: Chave a trocar.
        value: Chave nova.

    Returns:
        True se deu para conferir a chave na SerpApi.

    Raises:
        InvalidKeyError: Chave fora do formato, repetida ou recusada pela SerpApi.
    """
    value, used = _check_key(session, value, editing=key)
    key.key = value
    session.add(key)
    session.commit()
    if used is not None:
        _set_usage(session, key, used)
    return used is not None


def remove_key(session: Session, key: SerpApiKey) -> None:
    """Remove a chave e a contagem de uso dela.

    O id pode ser reaproveitado por uma chave nova, por isso a contagem sai junto.

    Args:
        session: Sessão do banco.
        key: Chave a remover.
    """
    # O id pode ser reaproveitado por uma chave nova: a contagem desta sai junto.
    session.exec(delete(ApiUsage).where(col(ApiUsage.provider) == f"{PROVIDER}:{key.id}"))
    session.delete(key)
    session.commit()
