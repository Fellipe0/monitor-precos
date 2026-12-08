"""Atualização pelo próprio app.

A tag nova no GitHub vira uma release, o app instalado percebe, baixa o instalador e se
atualiza sem perder os dados.
"""

import hashlib
import tomllib
from pathlib import Path

import httpx
import pytest

from app import __version__
from app.services import updater

REPO_URL = "https://github.com/Fellipe0/monitor-precos"
SETUP = b"instalador da 0.2.0"


def asset(name: str, content: bytes = SETUP, digest: str | None = None) -> dict:
    """Arquivo de release do GitHub.

    Args:
        name: Nome do arquivo.
        content: Conteúdo, para calcular o SHA-256.
        digest: SHA-256 publicado; padrão: o do conteúdo.

    Returns:
        O arquivo como a API do GitHub devolve.
    """
    return {
        "name": name,
        "browser_download_url": f"{REPO_URL}/releases/download/v0.2.0/{name}",
        "digest": digest or "sha256:" + hashlib.sha256(content).hexdigest(),
    }


def release_json(tag: str = "v0.2.0", assets: list[dict] | None = None) -> dict:
    """Release do GitHub, com os instaladores dos três sistemas por padrão.

    Args:
        tag: Tag da release.
        assets: Arquivos da release.

    Returns:
        A release como a API do GitHub devolve.
    """
    return {
        "tag_name": tag,
        "html_url": f"{REPO_URL}/releases/tag/{tag}",
        "assets": assets
        if assets is not None
        else [
            asset("PriceMonitor-0.2.0-setup.exe"),
            asset("price-monitor_0.2.0_amd64.deb"),
            asset("PriceMonitor-0.2.0.dmg"),
        ],
    }


@pytest.fixture
def github(monkeypatch):
    """GitHub simulado: a última release e os arquivos dela.

    O app finge estar na versão 0.1.0, no Windows.

    Args:
        monkeypatch: Fixture do pytest para trocar o cliente e a versão.

    Returns:
        Estado da simulação: release, arquivos, status e requisições feitas.
    """
    fake = {"release": release_json(), "files": {}, "status": 200, "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        """Responde a última release e os arquivos cadastrados; o resto é 404.

        Args:
            request: Requisição feita.

        Returns:
            A resposta simulada.
        """
        fake["requests"].append(str(request.url))
        if request.url.path.endswith("/releases/latest"):
            return httpx.Response(fake["status"], json=fake["release"])
        name = request.url.path.rsplit("/", 1)[-1]
        if name in fake["files"]:
            return httpx.Response(200, content=fake["files"][name])
        return httpx.Response(404)

    monkeypatch.setattr(
        updater, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setattr(updater, "CURRENT", "0.1.0")
    monkeypatch.setattr(updater.sys, "platform", "win32")
    return fake


def test_app_version_is_the_one_in_pyproject():
    """A versão do app é a do pyproject.toml."""
    # A release confere a tag com o pyproject.toml; o app compara com __version__.
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("v0.2.0", (0, 2, 0)),
        ("0.10.1", (0, 10, 1)),
        ("v1.0", (1, 0)),
        ("v0.2.0-beta", None),
        ("nightly", None),
        ("", None),
    ],
)
def test_version_from_tag(text, expected):
    """A versão sai da tag; pré-versão e texto solto não contam."""
    assert updater.parse_version(text) == expected


def test_newer_tag_is_offered_as_update(github):
    """Tag mais nova é oferecida como atualização."""
    release = updater.check()
    assert release is not None
    assert release.version == "0.2.0"
    assert release.page_url == f"{REPO_URL}/releases/tag/v0.2.0"
    assert release.asset_name == "PriceMonitor-0.2.0-setup.exe"
    assert updater.available() == release
    assert github["requests"] == [
        "https://api.github.com/repos/Fellipe0/monitor-precos/releases/latest"
    ]


def test_version_compare_is_numeric_not_text(github):
    """As versões são comparadas como números, não como texto."""
    updater.CURRENT = "0.9.0"
    github["release"] = release_json("v0.10.0")
    assert updater.check().version == "0.10.0"


@pytest.mark.parametrize("tag", ["v0.1.0", "v0.0.9", "v0.2.0-rc1", "sem-versao"])
def test_same_older_or_odd_tag_is_not_an_update(github, tag):
    """Tag igual, mais velha ou estranha não é atualização."""
    github["release"] = release_json(tag)
    assert updater.check() is None
    assert updater.available() is None


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("win32", "PriceMonitor-0.2.0-setup.exe"),
        ("linux", "price-monitor_0.2.0_amd64.deb"),
        ("darwin", "PriceMonitor-0.2.0.dmg"),
    ],
)
def test_each_system_gets_its_own_installer(github, monkeypatch, platform, expected):
    """Cada sistema recebe o próprio instalador."""
    monkeypatch.setattr(updater.sys, "platform", platform)
    assert updater.check().asset_name == expected


def test_release_still_building_has_no_installer_yet(github):
    """Release ainda sem o instalador do sistema aparece só com o link."""
    # O .dmg entra na release depois: a versão aparece, mas só com o link da página.
    github["release"] = release_json(assets=[asset("price-monitor_0.2.0_amd64.deb")])
    release = updater.check()
    assert release.version == "0.2.0"
    assert release.asset_url is None
    assert not updater.can_install(release)


def test_offline_or_without_releases_the_app_keeps_working(github, monkeypatch):
    """Sem internet ou sem release, o app segue funcionando."""
    github["status"] = 404
    assert updater.check() is None

    def offline():
        """Cliente HTTP sem internet.

        Returns:
            Cliente cujas requisições falham com ConnectError.
        """

        def fail(request):
            """Simula a falta de internet.

            Args:
                request: Requisição feita.

            Raises:
                httpx.ConnectError: Sempre.
            """
            raise httpx.ConnectError("sem internet", request=request)

        return httpx.Client(transport=httpx.MockTransport(fail))

    monkeypatch.setattr(updater, "_client", offline)
    assert updater.check() is None


def test_previous_update_found_is_kept_when_github_fails(github):
    """Com o GitHub fora, a atualização já achada é mantida."""
    found = updater.check()
    github["status"] = 500
    assert updater.check() is None
    assert updater.available() == found


def test_only_the_installed_windows_app_installs_by_itself(github, monkeypatch):
    """Só o app instalado no Windows se atualiza sozinho."""
    release = updater.check()
    assert not updater.can_install(release)  # código-fonte: atualiza com git pull
    monkeypatch.setattr(updater, "FROZEN", True)
    assert updater.can_install(release)
    monkeypatch.setattr(updater.sys, "platform", "linux")  # .deb pede senha; .dmg é arrastar
    assert not updater.can_install(updater.check())


def test_download_checks_the_file_against_the_release(github, settings_dir):
    """O download é conferido com o SHA-256 da release."""
    github["files"]["PriceMonitor-0.2.0-setup.exe"] = SETUP
    path = updater.download(updater.check())
    assert path.read_bytes() == SETUP
    assert path.parent == settings_dir / "updates"


def test_corrupted_download_is_thrown_away(github, settings_dir):
    """Download que não confere é apagado."""
    github["files"]["PriceMonitor-0.2.0-setup.exe"] = b"pela metade"
    with pytest.raises(updater.UpdateError, match="não confere"):
        updater.download(updater.check())
    assert list((settings_dir / "updates").iterdir()) == []


def test_download_failure_is_reported(github):
    """Falha no download é informada."""
    with pytest.raises(updater.UpdateError, match="baixar"):
        updater.download(updater.check())  # arquivo não existe (404)


def test_installer_outside_the_project_repository_is_refused(github):
    """Instalador fora do repositório do projeto é recusado."""
    other = asset("PriceMonitor-0.2.0-setup.exe")
    other["browser_download_url"] = "https://example.com/PriceMonitor-0.2.0-setup.exe"
    github["release"] = release_json(assets=[other])
    release = updater.check()
    assert release.asset_url is None
    with pytest.raises(updater.UpdateError):
        updater.download(release)


def test_install_downloads_then_closes_the_app(github, monkeypatch):
    """Instalar baixa o instalador e depois fecha o app."""
    closed = []
    github["files"]["PriceMonitor-0.2.0-setup.exe"] = SETUP
    updater.set_quit_hook(lambda: closed.append(True))
    updater.install(updater.check())
    assert closed == [True]
    assert updater.state.pending.read_bytes() == SETUP


def test_pending_installer_runs_after_the_app_closes(github, monkeypatch, tmp_path):
    """O instalador baixado roda depois que o app fecha."""
    started = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kw: started.append(args))
    assert updater.run_pending_installer() is False  # nada baixado: não abre nada
    setup = tmp_path / "PriceMonitor-0.2.0-setup.exe"
    updater.state.pending = setup
    assert updater.run_pending_installer() is True
    args = started[0]
    assert args[0] == str(setup)
    # Mesma pasta de instalação e mesma pasta de dados: só os arquivos do programa mudam.
    assert "/SILENT" in args and "/CLOSEAPPLICATIONS" in args
    assert "/RELAUNCH=1" in args  # o instalador abre o app de novo quando termina


def test_old_installers_are_removed_on_the_next_start(settings_dir):
    """Instaladores antigos são apagados ao abrir de novo."""
    old = settings_dir / "updates" / "PriceMonitor-0.1.0-setup.exe"
    old.parent.mkdir()
    old.write_bytes(b"velho")
    updater.cleanup()
    assert not old.parent.exists()
    updater.cleanup()  # sem pasta: não faz nada


@pytest.fixture
def settings_dir():
    """Pasta de dados do teste.

    Returns:
        O caminho de settings.data_dir.
    """
    from app.config import settings

    return settings.data_dir


# --- Tela -------------------------------------------------------------------------------------


@pytest.fixture
def new_version(monkeypatch):
    """Versão 0.2.0 já encontrada.

    Args:
        monkeypatch: Fixture do pytest (mantém o estado isolado).

    Returns:
        A release.
    """
    release = updater.Release(
        version="0.2.0",
        page_url=f"{REPO_URL}/releases/tag/v0.2.0",
        asset_name="PriceMonitor-0.2.0-setup.exe",
        asset_url=f"{REPO_URL}/releases/download/v0.2.0/PriceMonitor-0.2.0-setup.exe",
        sha256=None,
    )
    updater.state.available = release
    return release


def test_no_new_version_no_notice(client):
    """Sem versão nova, não há aviso."""
    assert "Nova versão" not in client.get("/").text


def test_new_version_notice_with_download_link(client, new_version):
    """O aviso de versão nova traz o link da release."""
    page = client.get("/").text
    assert "Nova versão 0.2.0" in page
    assert new_version.page_url in page
    assert 'hx-post="/update"' not in page  # fora do app instalado no Windows: só o link


def test_installed_windows_app_offers_update_button(client, new_version, monkeypatch):
    """O app instalado no Windows oferece o botão "Atualizar agora"."""
    monkeypatch.setattr(updater, "FROZEN", True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    page = client.get("/").text
    assert 'hx-post="/update"' in page
    assert "Atualizar agora" in page


def test_update_button_installs_and_keeps_data(client, new_version, monkeypatch):
    """O botão instala a versão nova e avisa que os dados ficam."""
    installed = []
    monkeypatch.setattr(updater, "FROZEN", True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    monkeypatch.setattr(updater, "install", installed.append)
    response = client.post("/update", headers={"hx-request": "true"})
    assert response.status_code == 200
    assert installed == [new_version]
    assert "abre de novo" in response.text


def test_update_failure_is_shown(client, new_version, monkeypatch):
    """Falha na atualização é mostrada na tela."""

    def broken(release):
        """Simula a falha no download.

        Args:
            release: Release (ignorada).

        Raises:
            updater.UpdateError: Sempre.
        """
        raise updater.UpdateError("Não foi possível baixar a atualização.")

    monkeypatch.setattr(updater, "FROZEN", True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    monkeypatch.setattr(updater, "install", broken)
    response = client.post("/update", headers={"hx-request": "true"})
    assert "Não foi possível baixar" in response.text


def test_update_without_new_version_is_refused(client):
    """Atualizar sem versão nova é recusado."""
    assert client.post("/update").status_code == 409


def test_open_page_keeps_asking_for_new_version(client):
    """A página aberta pergunta por versão nova a cada minuto."""
    page = client.get("/").text
    assert 'hx-get="/update"' in page
    assert 'hx-trigger="every 60s"' in page


def test_new_version_found_while_app_is_open_shows_notice_without_reload(client, monkeypatch):
    """Versão nova achada com o app aberto aparece sem recarregar."""
    assert client.get("/update", headers={"hx-request": "true"}).status_code == 204
    monkeypatch.setattr(updater, "FROZEN", True)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    updater.state.available = updater.Release(
        version="0.2.0",
        page_url=f"{REPO_URL}/releases/tag/v0.2.0",
        asset_name="PriceMonitor-0.2.0-setup.exe",
        asset_url=f"{REPO_URL}/releases/download/v0.2.0/PriceMonitor-0.2.0-setup.exe",
        sha256=None,
    )
    response = client.get("/update", headers={"hx-request": "true"})
    assert response.status_code == 200
    assert "Nova versão 0.2.0" in response.text
    assert "Atualizar agora" in response.text
    assert 'hx-trigger="every' not in response.text  # achou: para de perguntar


def test_page_with_notice_does_not_keep_asking(client, new_version):
    """Página que já mostra o aviso não pergunta de novo."""
    assert 'hx-get="/update"' not in client.get("/").text
