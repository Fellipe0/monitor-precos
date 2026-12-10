"""Os ícones do repositório saem do desenho em pixel art de scripts/make_icons.py."""

import importlib.util
import types
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def load_make_icons() -> types.ModuleType:
    """Carrega scripts/make_icons.py como módulo (scripts/ não é pacote).

    Returns:
        O módulo carregado.
    """
    spec = importlib.util.spec_from_file_location("make_icons", ROOT / "scripts" / "make_icons.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pixels(path: Path) -> tuple[tuple[int, int], bytes]:
    """Tamanho e pixels RGBA de uma imagem, para comparar sem depender da compressão.

    Args:
        path: Caminho da imagem.

    Returns:
        (tamanho, bytes RGBA).
    """
    with Image.open(path) as im:
        rgba = im.convert("RGBA")
        return rgba.size, rgba.tobytes()


def test_icons_in_the_repository_match_the_drawing(tmp_path: Path) -> None:
    """Os PNG guardados são os que o script gera hoje: ninguém editou um à mão."""
    make_icons = load_make_icons()
    made = make_icons.build(tmp_path)
    assert made
    for relative in made:
        if relative.suffix == ".png":
            assert pixels(tmp_path / relative) == pixels(ROOT / relative), relative
        elif relative.suffix == ".svg":
            assert (tmp_path / relative).read_text() == (ROOT / relative).read_text(), relative


@pytest.mark.parametrize("name", ["icon.ico", "icon-dark.ico"])
def test_windows_icon_has_every_size_the_taskbar_asks_for(name: str) -> None:
    """O .ico tem dos 16 aos 256 px: a barra de tarefas não estica um ícone pequeno."""
    with Image.open(ROOT / "app" / "web" / "static" / name) as ico:
        sizes = {size[0] for size in ico.info["sizes"]}
    assert {16, 24, 32, 48, 64, 256} <= sizes


@pytest.mark.parametrize("name", ["apple-touch-icon.png", "icon-maskable-512.png"])
def test_home_screen_icons_have_no_transparent_corner(name: str) -> None:
    """O celular (Android e iPhone) recorta o ícone: um canto transparente ficaria preto."""
    with Image.open(ROOT / "mobile" / "public" / name) as im:
        alpha = im.convert("RGBA").getchannel("A")
    assert alpha.getextrema() == (255, 255)


def test_light_and_dark_icons_differ() -> None:
    """O ícone do tema escuro não é o mesmo do claro."""
    static = ROOT / "app" / "web" / "static"
    assert pixels(static / "icon.png") != pixels(static / "icon-dark.png")


@pytest.mark.parametrize("folder", ["app/web/static", "mobile/public"])
@pytest.mark.parametrize("layout", ["line", "stack"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_pixel_wordmark_comes_in_one_line_and_stacked(folder: str, layout: str, theme: str) -> None:
    """O letreiro "PRICE MONITOR" vem em uma e em duas linhas, nas duas cores, no PC e celular."""
    svg = (ROOT / folder / f"wordmark-{layout}-{theme}.svg").read_text()
    assert 'shape-rendering="crispEdges"' in svg  # pixels nítidos em qualquer tamanho
    assert "<title>Price Monitor</title>" in svg
