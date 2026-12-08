"""Atualização pelo próprio app, a partir das releases do GitHub.

Cada tag vX.Y.Z vira uma release com os instaladores (.github/workflows/release.yml). O
app instalado consulta a última release ao abrir e a cada 30 minutos (app/scheduler.py);
se ela for mais nova que a versão em uso, a tela mostra o aviso.

No Windows o botão "Atualizar agora" baixa o setup.exe da release, confere o arquivo com
o SHA-256 que o GitHub publica e fecha a janela. Com o monitor parado, o app abre o
instalador (app/desktop.py), que instala por cima na mesma pasta e abre o app de novo.
Banco, chaves e logs ficam na pasta do usuário (PriceMonitor dentro de %LOCALAPPDATA%),
que o instalador não toca; o banco é migrado para a versão nova quando o app abre.

No Linux (.deb pede senha) e no Mac (.dmg é arrastar) o aviso leva à página da release.
"""

import hashlib
import logging
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from app import __version__
from app.config import FROZEN, settings

log = logging.getLogger(__name__)

REPO = "Fellipe0/monitor-precos"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
CURRENT = __version__

# Instalador de cada sistema na release (packaging/).
INSTALLERS = {"win32": "-setup.exe", "linux": ".deb", "darwin": ".dmg"}
# Instala por cima, na pasta da versão anterior; fecha o app se ainda estiver aberto e,
# no fim, abre de novo (packaging/windows.iss).
INSTALLER_ARGS = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/RELAUNCH=1"]

_VERSION = re.compile(r"v?(\d+(?:\.\d+)*)")


class UpdateError(Exception):
    """Falha ao baixar ou conferir a atualização; a mensagem vai para a tela."""


@dataclass(frozen=True)
class Release:
    """Release do GitHub mais nova que a versão em uso.

    Attributes:
        version: Versão, sem o "v".
        page_url: Página da release.
        asset_name: Nome do instalador deste sistema, se houver.
        asset_url: Link de download do instalador.
        sha256: SHA-256 do instalador publicado pelo GitHub, se houver.
    """

    version: str
    page_url: str
    asset_name: str | None
    asset_url: str | None
    sha256: str | None


@dataclass
class State:
    """O que o app sabe da atualização enquanto está aberto.

    Attributes:
        available: Release nova encontrada, se houver.
        pending: Instalador baixado; roda quando a janela fechar.
        quit_hook: Função que fecha a janela para o instalador rodar.
    """

    available: Release | None = None
    pending: Path | None = None  # instalador baixado, roda quando a janela fechar
    quit_hook: Callable[[], None] | None = None


state = State()


def parse_version(text: str) -> tuple[int, ...] | None:
    """Converte a tag em números: "v0.2.0" → (0, 2, 0).

    Args:
        text: Tag ou versão.

    Returns:
        A versão como tupla, ou None para pré-versão (-beta, -rc1) ou texto solto.
    """
    match = _VERSION.fullmatch(text.strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def _client() -> httpx.Client:
    """Cliente HTTP para a API e os downloads do GitHub.

    Returns:
        O cliente, com timeout, redirecionamentos e cabeçalhos da API.
    """
    return httpx.Client(
        timeout=30,
        follow_redirects=True,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "price-monitor"},
    )


def _installer(assets: list[dict]) -> dict | None:
    """Acha o instalador deste sistema entre os arquivos da release.

    Args:
        assets: Arquivos da release, como a API do GitHub devolve.

    Returns:
        O arquivo do instalador (só links de download do próprio repositório), ou None.
    """
    suffix = INSTALLERS.get(sys.platform)
    for item in assets:
        name, url = item.get("name", ""), item.get("browser_download_url", "")
        if suffix and name.endswith(suffix) and url.startswith(DOWNLOAD_PREFIX):
            return item
    return None


def _latest() -> Release | None:
    """Consulta a última release no GitHub.

    Returns:
        A release, se for mais nova que a versão em uso; senão, None.
    """
    with _client() as client:
        response = client.get(LATEST_URL)
    if response.status_code != 200:  # 404: o repositório ainda não tem release
        log.info("GitHub respondeu %s ao procurar atualização", response.status_code)
        return None
    data = response.json()
    tag = data.get("tag_name", "")
    version = parse_version(tag)
    if version is None or version <= parse_version(CURRENT):
        return None
    item = _installer(data.get("assets", [])) or {}
    digest = item.get("digest") or ""
    return Release(
        version=tag.removeprefix("v"),
        page_url=data.get("html_url") or f"https://github.com/{REPO}/releases/latest",
        asset_name=item.get("name"),
        asset_url=item.get("browser_download_url"),
        sha256=digest.removeprefix("sha256:") if digest.startswith("sha256:") else None,
    )


def check() -> Release | None:
    """Procura versão nova. Sem internet ou com o GitHub fora, fica com o que já sabia.

    Returns:
        A release nova, ou None se não há (ou não deu para consultar).
    """
    try:
        release = _latest()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("Não foi possível procurar atualização: %s", exc)
        return None
    if release is not None:
        if release != state.available:
            log.info("Nova versão disponível: %s (em uso: %s)", release.version, CURRENT)
        state.available = release
    return release


def available() -> Release | None:
    """Release nova já encontrada.

    Returns:
        A release, ou None.
    """
    return state.available


def can_install(release: Release | None) -> bool:
    """Diz se o app pode se atualizar sozinho.

    Só o app instalado no Windows se atualiza sozinho (o código-fonte usa git pull).

    Args:
        release: Release nova.

    Returns:
        True se há instalador e o app é o instalado no Windows.
    """
    return bool(FROZEN and sys.platform == "win32" and release and release.asset_url)


def _updates_dir() -> Path:
    """Pasta onde o instalador é baixado.

    Returns:
        <dados>/updates.
    """
    return settings.data_dir / "updates"


def download(release: Release) -> Path:
    """Baixa o instalador para <dados>/updates e confere com o SHA-256 da release.

    Args:
        release: Release a baixar.

    Returns:
        O caminho do instalador baixado.

    Raises:
        UpdateError: Sem instalador para este sistema, falha no download ou arquivo que
            não confere com o da release.
    """
    if not release.asset_url or not release.asset_url.startswith(DOWNLOAD_PREFIX):
        raise UpdateError("Esta versão não tem instalador para este sistema.")
    folder = _updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release.asset_name
    digest = hashlib.sha256()
    try:
        with _client() as client, client.stream("GET", release.asset_url) as response:
            response.raise_for_status()
            with target.open("wb") as file:
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    file.write(chunk)
    except httpx.HTTPError as exc:
        target.unlink(missing_ok=True)
        log.warning("Falha ao baixar %s: %s", release.asset_url, exc)
        raise UpdateError("Não foi possível baixar a atualização. Tente de novo mais tarde.")
    if release.sha256 and digest.hexdigest() != release.sha256:
        target.unlink()
        raise UpdateError("O arquivo baixado não confere com o da release. Tente de novo.")
    log.info("Atualização %s baixada em %s", release.version, target)
    return target


def set_quit_hook(hook: Callable[[], None]) -> None:
    """Guarda como fechar a janela (app/desktop.py) para o instalador rodar.

    Args:
        hook: Função que fecha a janela.
    """
    state.quit_hook = hook


def install(release: Release) -> None:
    """Baixa o instalador e fecha o app.

    O instalador roda quando o monitor parar (run_pending_installer).

    Args:
        release: Release a instalar.

    Raises:
        UpdateError: O download falhou ou o arquivo não confere.
    """
    state.pending = download(release)
    if state.quit_hook:
        state.quit_hook()


def run_pending_installer() -> bool:
    """Abre o instalador baixado, desligado deste processo.

    Returns:
        True se havia instalador para abrir.
    """
    if state.pending is None:
        return False
    log.info("Abrindo o instalador %s", state.pending)
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen([str(state.pending), *INSTALLER_ARGS], creationflags=flags, close_fds=True)
    return True


def cleanup() -> None:
    """Ao abrir, apaga o instalador da atualização anterior (já instalada)."""
    shutil.rmtree(_updates_dir(), ignore_errors=True)
