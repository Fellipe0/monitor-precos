# PyInstaller: o app com janela numa pasta (onedir), base dos instaladores de cada sistema.
#   uv run --group build pyinstaller packaging/price_monitor.spec --noconfirm
# Sai em dist/PriceMonitor (Windows), dist/Price Monitor.app (Mac) ou dist/price-monitor (Linux).
import sys
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
NAME = "price-monitor" if sys.platform.startswith("linux") else "PriceMonitor"
# coincurve (assinatura Nostr do celular) carrega o _cffi_backend por dentro: sem isso o app
# instalado fecha ao abrir. /mobile/selftest confere no smoke_test.sh.
CC_DATAS, CC_BINARIES, CC_HIDDEN = collect_all("coincurve")
ICON = ROOT / "app" / "web" / "static" / ("icon.ico" if sys.platform == "win32" else "icon.png")

a = Analysis(
    [str(ROOT / "packaging" / "price_monitor.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "alembic.ini"), "."),
        (str(ROOT / "migrations"), "migrations"),
        (str(ROOT / "app" / "web" / "templates"), "app/web/templates"),
        (str(ROOT / "app" / "web" / "static"), "app/web/static"),
        # Aeroportos da aba Voos: a busca pelo nome da cidade funciona sem rede.
        (str(ROOT / "app" / "data"), "app/data"),
    ]
    # O extruct importa o mf2py, que lê as regras (JSON) da própria pasta ao carregar.
    + collect_data_files("mf2py")
    + CC_DATAS,
    binaries=CC_BINARIES,
    # app.sources carrega os leitores das lojas por nome; o Alembic lê as migrations do disco.
    hiddenimports=collect_submodules("app") + ["logging.config"] + CC_HIDDEN,
    excludes=["pytest", "ruff"],
)
# O hook do Playwright leva o driver (Node + JS) e também o Chromium que estiver no .venv: esse
# fica fora, porque o app instalado baixa o dele na 1ª vez (fetcher.install_browser).
a.datas = [entry for entry in a.datas if ".local-browsers" not in entry[0]]
a.binaries = [entry for entry in a.binaries if ".local-browsers" not in entry[0]]
# Linux: libstdc++ e libgcc_s ficam com as do sistema (o .deb depende delas), sempre iguais ou
# mais novas que as do Debian 12 do build. A cópia embutida impedia o Mesa do Debian 13 de
# carregar, e a janela caía com "Could not initialize GLX".
if sys.platform.startswith("linux"):
    a.binaries = [
        entry
        for entry in a.binaries
        if not Path(entry[0]).name.startswith(("libstdc++.so", "libgcc_s.so"))
    ]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    icon=str(ICON),
    console=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Price Monitor.app",
        icon=str(ICON),
        bundle_identifier="io.github.fellipe0.pricemonitor",
        version=version("price-monitor"),
        info_plist={"NSHighResolutionCapable": True, "LSMinimumSystemVersion": "12.0"},
    )
