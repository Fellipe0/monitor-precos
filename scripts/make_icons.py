"""Gera todos os ícones do app a partir do desenho em pixel art (grade 32x32).

Também gera o letreiro "PRICE MONITOR" em pixel art (SVG), numa linha e em duas.

O desenho é um cifrão ($) cuja barra é a barra inclinada do %, com as duas bolinhas do %
nos vãos do S. Há duas cores: azul com o $ branco (tema claro, e o ícone fixo do exe, dos
instaladores e do app do celular na tela inicial) e preto com o $ verde (tema escuro).

Para mudar o ícone, mude o desenho aqui e rode de novo; tests/test_icons.py confere que os
arquivos guardados são os que este script gera.

    uv run python scripts/make_icons.py
"""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
N = 32

# "#" é o cifrão. A grade inteira fica dentro do fundo arredondado.
GLYPH = [
    "................................",
    ".....................##.........",
    ".....................##.........",
    "....................##..........",
    "....................##..........",
    ".........##############.........",
    ".......#################........",
    "......####################......",
    "......###.........##..####......",
    "......###...##....##..####......",
    "......###..####..##.....##......",
    "......###..####..##.............",
    "......###...##..##..............",
    "......####......##..............",
    ".......################.........",
    ".........################.......",
    ".........#################......",
    "..............##......####......",
    "..............##..##...###......",
    ".............##..####..###......",
    "......###....##..####..###......",
    "......###...##....##...###......",
    "......###...##.........###......",
    "......####################......",
    ".......##################.......",
    "........###############.........",
    "..........##....................",
    "..........##....................",
    ".........##.....................",
    ".........##.....................",
    "................................",
    "................................",
]

# Quantos pixels cada uma das 5 primeiras linhas perde em cada canto (canto arredondado).
CORNER = [5, 3, 2, 1, 1]

LIGHT = {
    "bg": "#2f5bd3",  # o azul de destaque do app
    "bottom": "#2650bf",
    "edge": "#1d3c96",
    "shine": "#5d86f0",
    "shadow": "#1d3c96",
    "fg": "#ffffff",
}
DARK = {
    "bg": "#14171c",  # o fundo escuro do app
    "bottom": "#0e1014",
    "edge": "#000000",
    "shine": "#2f3542",
    "shadow": "#0a5a2a",
    "fg": "#4ade80",
}

ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]

# Letreiro "PRICE MONITOR": letras 5x7, como as de terminal.
FONT = {
    "P": ["####.", "#...#", "#...#", "####.", "#....", "#....", "#...."],
    "R": ["####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"],
    "I": ["#####", "..#..", "..#..", "..#..", "..#..", "..#..", "#####"],
    "C": [".####", "#....", "#....", "#....", "#....", "#....", ".####"],
    "E": ["#####", "#....", "#....", "####.", "#....", "#....", "#####"],
    "M": ["#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"],
    "O": [".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "N": ["#...#", "##..#", "#.#.#", "#.#.#", "#..##", "#...#", "#...#"],
    "T": ["#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."],
    " ": ["...", "...", "...", "...", "...", "...", "..."],
}
# Degradê do azul ao verde em 4 degraus (pixelado), e a sombra de 1 px.
WORDMARK = {
    "light": {"from": "#2f5bd3", "to": "#15803d", "shadow": "#b9c6ee"},
    "dark": {"from": "#7c9dff", "to": "#4ade80", "shadow": "#1e2943"},
}
STEPS = 4


def _rgba(color: str) -> tuple[int, int, int, int]:
    """Converte "#rrggbb" em RGBA opaco.

    Args:
        color: Cor em hexadecimal.

    Returns:
        A cor como tupla RGBA.
    """
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), 255


def _mask(rounded: bool) -> list[list[bool]]:
    """Pixels que fazem parte do fundo.

    Args:
        rounded: Se os cantos são arredondados (False: quadrado cheio, para o celular recortar).

    Returns:
        Grade N x N, True onde há fundo.
    """
    mask = [[True] * N for _ in range(N)]
    if rounded:
        for row, cut in enumerate(CORNER):
            for col in range(cut):
                for y, x in ((row, col), (row, N - 1 - col), (N - 1 - row, col)):
                    mask[y][x] = False
                mask[N - 1 - row][N - 1 - col] = False
    return mask


def draw(palette: dict[str, str], rounded: bool = True) -> Image.Image:
    """Desenha o ícone 32x32.

    Args:
        palette: Cores (LIGHT ou DARK).
        rounded: Cantos arredondados com borda e brilho; False dá um quadrado liso.

    Returns:
        A imagem RGBA 32x32.
    """
    mask = _mask(rounded)

    def inside(y: int, x: int) -> bool:
        """Se o pixel existe e é fundo.

        Args:
            y: Linha.
            x: Coluna.

        Returns:
            True se está dentro do fundo.
        """
        return 0 <= y < N and 0 <= x < N and mask[y][x]

    image = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    px = image.load()
    for y in range(N):
        for x in range(N):
            if not mask[y][x]:
                continue
            color = palette["bg"]
            if rounded and inside(y - 1, x) and not inside(y - 2, x):
                color = palette["shine"]
            if rounded and inside(y + 1, x) and not inside(y + 2, x):
                color = palette["bottom"]
            if rounded and not all(
                inside(y + dy, x + dx) for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1))
            ):
                color = palette["edge"]
            px[x, y] = _rgba(color)
    glyph = [[c == "#" for c in row] for row in GLYPH]
    for y in range(N - 1):
        for x in range(N - 1):
            if glyph[y][x] and not glyph[y + 1][x + 1] and inside(y + 1, x + 1):
                px[x + 1, y + 1] = _rgba(palette["shadow"])  # sombra de 1 px para baixo/direita
    for y in range(N):
        for x in range(N):
            if glyph[y][x]:
                px[x, y] = _rgba(palette["fg"])
    return image


def padded(image: Image.Image, color: str, pad: int = 6) -> Image.Image:
    """Põe margem de fundo em volta, para o $ caber no círculo que o celular recorta.

    Args:
        image: Ícone quadrado liso (draw com rounded=False).
        color: Cor do fundo da margem.
        pad: Margem em pixels da grade, de cada lado.

    Returns:
        A imagem com a margem.
    """
    side = image.width + 2 * pad
    canvas = Image.new("RGBA", (side, side), _rgba(color))
    canvas.alpha_composite(image, (pad, pad))
    return canvas


def scaled(image: Image.Image, size: int) -> Image.Image:
    """Amplia mantendo o pixel art nítido; reduz suavizando.

    Args:
        image: Ícone em pixel art.
        size: Lado desejado em pixels.

    Returns:
        A imagem no tamanho pedido.
    """
    grid = image.width
    if size % grid == 0:
        return image.resize((size, size), Image.Resampling.NEAREST)
    factor = size // grid + 1
    big = image.resize((grid * factor, grid * factor), Image.Resampling.NEAREST)
    return big.resize((size, size), Image.Resampling.LANCZOS)


def text_grid(text: str) -> list[str]:
    """Escreve o texto com a fonte 5x7, uma coluna vazia entre as letras.

    Args:
        text: Texto em maiúsculas (só as letras de FONT).

    Returns:
        As 7 linhas da grade, com "#" onde há pixel.
    """
    rows = [".".join(FONT[ch][row] for ch in text) for row in range(7)]
    return rows


def wordmark_grid(layout: str) -> list[str]:
    """Grade do letreiro.

    Args:
        layout: "line" (PRICE MONITOR numa linha) ou "stack" (PRICE em cima de MONITOR).

    Returns:
        As linhas da grade, todas da mesma largura.
    """
    if layout == "line":
        return text_grid("PRICE MONITOR")
    top, bottom = text_grid("PRICE"), text_grid("MONITOR")
    width = len(bottom[0])
    return [row.ljust(width, ".") for row in top] + ["." * width, "." * width] + bottom


def _mix(start: str, end: str, t: float) -> str:
    """Cor entre duas.

    Args:
        start: Cor do começo ("#rrggbb").
        end: Cor do fim.
        t: De 0 (começo) a 1 (fim).

    Returns:
        A cor misturada em "#rrggbb".
    """
    a, b = _rgba(start), _rgba(end)
    return "#" + "".join(f"{round(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))


def wordmark_svg(layout: str, theme: str) -> str:
    """Desenha o letreiro em SVG: um quadrado por pixel, nítido em qualquer tamanho.

    Args:
        layout: "line" ou "stack".
        theme: "light" ou "dark".

    Returns:
        O SVG.
    """
    grid = wordmark_grid(layout)
    colors = WORDMARK[theme]
    width, height = len(grid[0]), len(grid)
    paths: dict[str, list[str]] = {}
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            if cell == "#":
                paths.setdefault(colors["shadow"], []).append(f"M{x + 1} {y + 1}h1v1h-1z")
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            if cell == "#":
                step = min(STEPS - 1, x * STEPS // width)
                color = _mix(colors["from"], colors["to"], step / (STEPS - 1))
                paths.setdefault(color, []).append(f"M{x} {y}h1v1h-1z")
    body = "".join(f'<path fill="{color}" d="{"".join(d)}"/>' for color, d in paths.items())
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width + 1} {height + 1}" '
        f'width="{(width + 1) * 2}" height="{(height + 1) * 2}" shape-rendering="crispEdges">'
        f"<title>Price Monitor</title>{body}</svg>\n"
    )


def build(root: Path = ROOT) -> list[Path]:
    """Grava todos os ícones.

    Args:
        root: Raiz onde gravar (a do repositório, ou uma pasta de teste).

    Returns:
        Os caminhos gravados, relativos a root.
    """
    light, dark = draw(LIGHT), draw(DARK)
    square = padded(draw(LIGHT, rounded=False), LIGHT["bg"])
    files: dict[str, Image.Image] = {
        "app/web/static/icon.png": scaled(light, 256),
        "app/web/static/icon-dark.png": scaled(dark, 256),
        "mobile/public/icon-192.png": scaled(light, 192),
        "mobile/public/icon-dark-192.png": scaled(dark, 192),
        "mobile/public/icon-512.png": scaled(light, 512),
        # Tela inicial do celular: quadrado cheio, o sistema recorta o formato.
        "mobile/public/icon-maskable-512.png": scaled(square, 512),
        "mobile/public/apple-touch-icon.png": scaled(square, 180),
    }
    made = []
    for relative, image in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, optimize=True)
        made.append(Path(relative))
    for name, image in (("icon.ico", light), ("icon-dark.ico", dark)):
        relative = Path("app/web/static") / name
        frames = [scaled(image, size) for size in ICO_SIZES]
        frames[-1].save(
            root / relative, sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1]
        )
        made.append(relative)
    for folder in ("app/web/static", "mobile/public"):
        for layout in ("line", "stack"):
            for theme in ("light", "dark"):
                relative = Path(folder) / f"wordmark-{layout}-{theme}.svg"
                (root / relative).write_text(wordmark_svg(layout, theme))
                made.append(relative)
    return made


if __name__ == "__main__":
    for path in build():
        print(path)
