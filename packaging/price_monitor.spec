# PyInstaller: o app com janela numa pasta (onedir), base dos instaladores de cada sistema.
#   uv run --group build pyinstaller packaging/price_monitor.spec --noconfirm
# Sai em dist/PriceMonitor (Windows), dist/Price Monitor.app (Mac) ou dist/price-monitor (Linux).
import sys
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
NAME = "price-monitor" if sys.platform.startswith("linux") else "PriceMonitor"
ICON = ROOT / "app" / "web" / "static" / ("icon.ico" if sys.platform == "win32" else "icon.png")

a = Analysis(
    [str(ROOT / "packaging" / "price_monitor.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "alembic.ini"), "."),
        (str(ROOT / "migrations"), "migrations"),
        (str(ROOT / "app" / "web" / "templates"), "app/web/templates"),
        (str(ROOT / "app" / "web" / "static"), "app/web/static"),
    ]
    # O extruct importa o mf2py, que lê as regras (JSON) da própria pasta ao carregar.
    + collect_data_files("mf2py"),
    # app.sources carrega os leitores das lojas por nome; o Alembic lê as migrations do disco.
    hiddenimports=collect_submodules("app") + ["logging.config"],
    excludes=["pytest", "ruff"],
)
# O hook do Playwright leva o driver (Node + JS) e também o Chromium que estiver no .venv: esse
# fica fora, porque o app instalado baixa o dele na 1ª vez (fetcher.install_browser).
a.datas = [entry for entry in a.datas if ".local-browsers" not in entry[0]]
a.binaries = [entry for entry in a.binaries if ".local-browsers" not in entry[0]]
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
