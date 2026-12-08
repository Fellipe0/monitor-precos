"""É o mesmo produto? Compara o produto monitorado com um candidato de outra loja."""

import re
import unicodedata
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app.config import settings

GENERIC_WORDS = {
    "original", "lancamento", "envio", "imediato", "oferta", "promocao", "frete", "gratis",
    "garantia", "nf", "nota", "fiscal", "lacrado", "pronta", "entrega", "novo", "nova",
    "com", "de", "da", "do", "e", "para", "a", "o", "em", "smartphone", "celular",
}  # fmt: skip
COLORS = {
    "preto", "branco", "azul", "vermelho", "verde", "rosa", "cinza", "prata", "dourado",
    "roxo", "amarelo", "grafite", "laranja", "marrom", "bege", "lilas", "titanio",
}  # fmt: skip
COLOR_ALIASES = {
    "black": "preto", "white": "branco", "blue": "azul", "red": "vermelho", "green": "verde",
    "pink": "rosa", "gray": "cinza", "grey": "cinza", "silver": "prata", "gold": "dourado",
    "purple": "roxo", "yellow": "amarelo", "graphite": "grafite", "titanium": "titanio",
}  # fmt: skip
VARIANTS = {"pro", "max", "plus", "mini", "ultra", "lite", "slim", "air", "fe", "neo", "edge"}
USED = re.compile(
    r"\b(usad[oa]s?|seminov[oa]|recondicionad[oa]|vitrine|refurbished|outlet|mostruario"
    r"|open box|com defeito|defeituos[oa]|avariad[oa])\b"
)
# Medida com unidade: (grandeza, fator para a unidade base). "1L" = "1000ml", "1kg" = "1000g".
UNITS = {
    "ml": ("volume", 1), "l": ("volume", 1000), "lt": ("volume", 1000),
    "lts": ("volume", 1000), "litro": ("volume", 1000), "litros": ("volume", 1000),
    "g": ("peso", 1), "kg": ("peso", 1000),
    "w": ("potência", 1), "watts": ("potência", 1), "kw": ("potência", 1000),
    "mah": ("bateria", 1), "hz": ("frequência", 1),
    "btu": ("refrigeração", 1), "btus": ("refrigeração", 1),
    "pol": ("tela", 1), "polegada": ("tela", 1), "polegadas": ("tela", 1),
    "gb": ("capacidade", 1), "tb": ("capacidade", 1024),
}  # fmt: skip
MEASURE_UNIT = re.compile(r"\b(\d+(?:[.,]\d+)*)\s*(" + "|".join(UNITS) + r")\b")
# Tipo de cooktop/fogão: um a gás nunca é o de indução.
FUEL = {"gas", "inducao"}
# Primeira palavra do anúncio que diz que ele vende um acessório ("Capa iPhone 15").
ACCESSORIES = {
    "capa", "capinha", "case", "pelicula", "suporte", "cabo", "carregador", "adaptador",
    "refil", "filtro", "tampa", "grade", "trempe", "protetor", "bolsa", "adesivo", "skin",
    "pulseira", "peca", "pecas", "botao", "manopla", "resistencia", "controle", "fonte",
}  # fmt: skip
VOLTAGE = re.compile(r"\b(110|127|220)\s*v\b|\bbivolt\b")
# Quantidade do anúncio, na ordem de confiança. "N pack" só com hífen ou junto ("2-Pack",
# "3pack"): "Wi-Fi 6 Pack" não é pack de 6.
PACK = (
    # normalizado: "kit 2", "pack com 3", "kit c/2" (vira "kit c 2")
    re.compile(r"\b(?:kit|pack)\s*(?:com\s*|c\s+)?(\d+)\b"),
    # normalizado: "3 unidades" ("5 peças" não: é um jogo só, o preço não se divide)
    re.compile(r"\b(\d+)\s*(?:unidades?|unid|un)\b"),
)
PACK_RAW = re.compile(r"\b(\d+)(?:\s*-\s*|)(?:pack|kit)\b")  # texto original: "2-pack", "3pack"
KIT_WORD = re.compile(r"\b(?:kit|pack)\b")
# "5 bocas", "14 serviços", "65 polegadas": a mesma palavra com outro número é outro produto.
COUNT = re.compile(r"\b(\d+)\s+([a-z]{3,})\b")
# Fora quantidade do anúncio (pack: preço por unidade), litros (regra própria) e prazo.
COUNT_SKIP = {
    "unidade", "unidades", "unid", "pack", "kit", "litro", "litros", "lts", "mes", "meses",
    "ano", "anos", "vezes", *UNITS,
}  # fmt: skip
# "Grade para cooktop", "Fonte p/ roteador": acessório do produto, não o produto.
FOR = re.compile(r"\b(?:para|p|compativel(?: com)?)\s+([a-z][a-z0-9]*)")
# Medida, não modelo: "128gb", "80l", "220v", "5ghz", "144hz", "48mp", "1080p", "13700k".
MEASURE = re.compile(
    r"\d+(?:gb|tb|mb|l|lt|lts|litros?|v|w|kw|ghz|mhz|hz|mah|mp|pol|k|p|mm|cm|m|kg|g|ml|btu|x|un)"
)


@dataclass
class MatchResult:
    """Resultado da comparação entre o produto e um candidato.

    Attributes:
        score: Nota de 0 a 1.
        status: "auto", "pending" ou "rejected".
        reasons: Motivos da decisão, para mostrar na tela.
    """

    score: float
    status: str  # auto | pending | rejected
    reasons: list[str] = field(default_factory=list)


def normalize(text: str | None) -> str:
    """Normaliza o texto: minúsculas, sem acento e sem símbolo.

    Aspas depois de número viram polegadas ('55"' = "55pol").

    Args:
        text: Texto a normalizar.

    Returns:
        O texto normalizado ("" para None).
    """
    text = re.sub(r"(\d)\s*(?:\"|”|″|'')", r"\1pol ", (text or "").lower())
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.,]+", " ", text)).strip()


def _clean_words(norm: str) -> str:
    """Texto para a similaridade: sem palavras genéricas, "128 gb" = "128gb", black = preto.

    Args:
        norm: Texto já normalizado.

    Returns:
        As palavras que importam, separadas por espaço.
    """
    norm = re.sub(r"(\d+(?:[.,]\d+)?)\s+(gb|tb|v|l|w|mah|mp|pol)\b", r"\1\2", norm)
    words = (COLOR_ALIASES.get(w, w) for w in norm.replace(",", " ").split())
    return " ".join(w for w in words if w not in GENERIC_WORDS)


def words(title: str | None) -> list[str]:
    """Palavras que importam no nome: sem genéricas, "80 litros" = "80l", "128 gb" = "128gb".

    Args:
        title: Nome do produto ou anúncio.

    Returns:
        As palavras, na ordem do nome.
    """
    norm = re.sub(r"(\d+(?:[.,]\d+)?)\s*(?:litros?|lts?)\b", r"\1l", normalize(title))
    return _clean_words(norm).split()


def _number(text: str) -> float:
    """Lê um número do nome: "3,5" = 3.5, "2.4" = 2.4, "20.000" e "1,000" = milhar.

    Args:
        text: Número em texto.

    Returns:
        O número.
    """
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", text):
        return float(re.sub(r"[.,]", "", text))
    return float(text.replace(",", "."))


def measures(norm: str) -> dict[str, set[float]]:
    """Medidas do nome por grandeza, na unidade base.

    Exemplo: {"volume": {500.0}, "peso": {1000.0}}. "5g"/"4g" é rede de celular, não peso.

    Args:
        norm: Nome já normalizado.

    Returns:
        {grandeza: valores na unidade base}.
    """
    found: dict[str, set[float]] = {}
    for number, unit in MEASURE_UNIT.findall(norm):
        kind, factor = UNITS[unit]
        value = round(_number(number) * factor, 3)
        if kind == "peso" and unit == "g" and value < 10:
            continue
        found.setdefault(kind, set()).add(value)
    return found


def _label(kind: str, value: float) -> str:
    """Texto de uma medida para os motivos da comparação ("1.5L", "500g", '55"').

    Args:
        kind: Grandeza (volume, peso, potência...).
        value: Valor na unidade base.

    Returns:
        A medida com a unidade.
    """
    if kind == "volume":
        return f"{value / 1000:g}L" if value >= 1000 else f"{value:g}ml"
    if kind == "peso":
        return f"{value / 1000:g}kg" if value >= 1000 else f"{value:g}g"
    suffix = {
        "potência": "W",
        "bateria": "mAh",
        "frequência": "Hz",
        "refrigeração": "BTU",
        "tela": '"',
    }
    return f"{value:g}{suffix.get(kind, 'GB')}"


def pack_size(title: str | None) -> int:
    """Quantas unidades o anúncio vende.

    "Pack com 3 Unidades" = 3, "2-Pack" = 2, sem nada = 1, "kit"/"pack" sem número = 0
    (quantidade não informada).

    Args:
        title: Nome do anúncio.

    Returns:
        O número de unidades.
    """
    norm = normalize(title)
    for pattern in PACK:
        if found := pattern.search(norm):
            return int(found.group(1))
    if found := PACK_RAW.search((title or "").lower()):
        return int(found.group(1))
    return 0 if KIT_WORD.search(norm) else 1


def model_codes(title: str | None) -> set[str]:
    """Códigos de modelo no nome.

    Palavra com letra e número ("BE22", "IE60P", "G203"), fora medidas e padrões ("wifi6",
    "hdr10", "usb3").

    Args:
        title: Nome do produto ou anúncio.

    Returns:
        Os códigos encontrados, normalizados.
    """
    return {
        w
        for w in re.split(r"[\s.,]+", normalize(title))
        if len(w) >= 3
        and re.search(r"[a-z]", w)
        and re.search(r"\d", w)
        and not MEASURE.fullmatch(w)
        and not w.startswith(("wifi", "hdr", "usb"))
    }


def _same_model(a: str, b: str) -> bool:
    """Diz se os nomes podem ser do mesmo modelo.

    Os dois nomes trazem código de modelo e nenhum aparece no outro ("BE22" × "Archer
    BE230"): é outro produto. Junto e sem símbolo, "SM-A155M" = "SMA155M".

    Args:
        a: Nome do produto.
        b: Nome do candidato.

    Returns:
        False só quando os códigos de modelo não batem.
    """
    codes_a, codes_b = model_codes(a), model_codes(b)
    if not codes_a or not codes_b:
        return True  # sem código num dos nomes: não dá para dizer
    compact_a, compact_b = (re.sub(r"[^a-z0-9]", "", normalize(t)) for t in (a, b))
    return any(c in compact_b for c in codes_a) or any(c in compact_a for c in codes_b)


def _singular(word: str) -> str:
    """Mesma palavra no singular e no plural.

    "5 bocas" × "1 boca", "2 botões" × "1 botão", "4 queimadores" × "1 queimador".

    Args:
        word: Palavra normalizada.

    Returns:
        A palavra no singular.
    """
    if word.endswith("oes"):
        return word[:-3] + "ao"
    if re.search(r"[rzl]es$", word):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def attributes(title: str) -> dict:
    """Atributos do nome que diferenciam produtos.

    Args:
        title: Nome do produto ou anúncio.

    Returns:
        Contagens ("5 bocas"), medidas, tipo (gás/indução), primeira palavra, voltagem,
        cores, versões (pro/max...) e se é usado.
    """
    norm = normalize(title)
    words = {COLOR_ALIASES.get(w, w) for w in norm.replace(",", " ").replace(".", " ").split()}
    voltages = set()
    for match in VOLTAGE.finditer(norm):
        voltages.add({"127": "110"}.get(match.group(1), match.group(1)) or "bivolt")
    counts: dict[str, set[str]] = {}
    for number, word in COUNT.findall(PACK[0].sub(" ", norm)):  # sem o "kit com 2"
        if word not in COUNT_SKIP:
            counts.setdefault(_singular(word), set()).add(number)
    leading = [w for w in norm.replace(",", " ").split() if w not in GENERIC_WORDS]
    return {
        "counts": counts,
        "measures": measures(norm),
        "fuel": words & FUEL,
        "lead": leading[0] if leading else "",
        "voltage": voltages,
        "colors": words & COLORS,
        "variants": words & VARIANTS,
        "used": bool(USED.search(norm)),
    }


def _conflicts(a: dict, b: dict) -> list[str]:
    """Motivos para o candidato não ser o produto.

    Args:
        a: product_facts do produto.
        b: attributes do candidato.

    Returns:
        Os conflitos encontrados (vazio se nenhum).
    """
    reasons = []
    if b["lead"] in ACCESSORIES and b["lead"] not in a["words"]:
        reasons.append(f"acessório ({b['lead']})")
    for kind, theirs in b["measures"].items():
        mine = a["measures"].get(kind, set())
        # Medida a mais num dos nomes não conta (RAM não dita, freezer 90L da geladeira 375L).
        if mine - theirs and theirs - mine:
            only = (
                " / ".join(_label(kind, v) for v in sorted(s))
                for s in (mine - theirs, theirs - mine)
            )
            reasons.append(f"{kind} diferente ({' × '.join(only)})")
    if a["fuel"] and b["fuel"] and not a["fuel"] & b["fuel"]:
        reasons.append("gás × indução")
    if a["voltage"] and b["voltage"] and not a["voltage"] & b["voltage"]:
        reasons.append("voltagem diferente")
    if a["colors"] and b["colors"] and not a["colors"] & b["colors"]:
        reasons.append("cor diferente")
    # Versão que só um dos nomes do produto diz ("Touch Plus") é opcional; a que todos dizem,
    # não; e nenhuma que nenhum nome diz.
    if b["variants"] - a["variants"] or a["required_variants"] - b["variants"]:
        reasons.append("versão diferente (pro/max/plus/mini…)")
    for word, numbers in b["counts"].items():
        if word in a["counts"] and not numbers & a["counts"][word]:
            mine, theirs = ("/".join(sorted(n)) for n in (a["counts"][word], numbers))
            reasons.append(f"número diferente ({mine} × {theirs} {word})")
    # Quantidade (pack/kit) não é outro produto: o preço é comparado por unidade
    # (pricing.unit_price) e, com "Aceitar packs" desmarcado, a descoberta não traz pack novo.
    if a["used"] != b["used"]:
        reasons.append("usado/recondicionado")
    return reasons


def product_facts(names: list) -> dict:
    """O que os nomes do produto (o próprio e os links) dizem juntos.

    Um nome sem voltagem não deixa passar outra voltagem que outro nome diz. Também as
    primeiras palavras de cada nome (o que o produto é, para achar "X para cooktop") e,
    com 2 nomes ou mais, as palavras que todos têm (o que todo vendedor escreve).

    Args:
        names: Objetos com `title`: o produto e os links dele.

    Returns:
        Os atributos somados dos nomes, as versões que todos dizem, as categorias e as
        palavras comuns.
    """
    titles = [n.title for n in names]
    each = [attributes(t) for t in titles]
    counts: dict[str, set[str]] = {}
    for a in each:
        for word, numbers in a["counts"].items():
            counts.setdefault(word, set()).update(numbers)
    word_sets = [set(words(t)) for t in titles]
    category = set()
    for t in titles:
        leading = [w for w in normalize(t).replace(",", " ").split() if w not in GENERIC_WORDS]
        category.update([w for w in leading if not w[0].isdigit()][:2])
    sizes: dict[str, set[float]] = {}
    for a in each:
        for kind, values in a["measures"].items():
            sizes.setdefault(kind, set()).update(values)
    return {
        "measures": sizes,
        "fuel": set().union(*(a["fuel"] for a in each)),
        "words": set().union(*word_sets),
        "voltage": set().union(*(a["voltage"] for a in each)),
        "colors": set().union(*(a["colors"] for a in each)),
        "variants": set().union(*(a["variants"] for a in each)),
        "required_variants": set.intersection(*(a["variants"] for a in each)),
        "used": each[0]["used"],
        "counts": counts,
        "category": category,
        "for": {w for t in titles for w in FOR.findall(normalize(t))},  # o produto é acessório
        "common": set.intersection(*word_sets) if len(word_sets) > 1 else set(),
    }


def _after_brand(title: str, brand: str) -> str:
    """Palavra logo depois da marca ("Dako Select" → "select"): a linha do produto.

    Args:
        title: Nome do produto ou anúncio.
        brand: Marca normalizada.

    Returns:
        A palavra, ou "" se a marca não aparece ou vem número, medida ou palavra genérica
        depois.
    """
    tokens = normalize(title).replace(",", " ").split()
    brand_words = brand.split()
    for i in range(len(tokens)):
        if tokens[i : i + len(brand_words)] == brand_words:
            after = tokens[i + len(brand_words) : i + len(brand_words) + 1]
        elif tokens[i] == brand.replace(" ", ""):
            after = tokens[i + 1 : i + 2]
        else:
            continue
        word = after[0] if after else ""
        return "" if not word.isalpha() or word in GENERIC_WORDS else word
    return ""


def _other_line(product, candidate_title: str, facts: dict) -> str | None:
    """Detecta outra linha da mesma marca ("Dako Select" × "Dako Supreme").

    A pessoa confirma se é o mesmo produto.

    Args:
        product: Produto (com `title` e `brand`).
        candidate_title: Nome do candidato.
        facts: product_facts do produto.

    Returns:
        O motivo para mostrar, ou None se não é outra linha.
    """
    brand = normalize(getattr(product, "brand", None))
    if not brand:
        return None
    theirs = _after_brand(candidate_title, brand)
    mine = _after_brand(product.title, brand)
    if not theirs or not mine or theirs in facts["words"] or mine in words(candidate_title):
        return None
    return f"linha diferente ({mine} × {theirs})"


def _status(score: float) -> str:
    """Converte a nota em decisão pelos limiares configurados.

    Args:
        score: Nota de 0 a 1.

    Returns:
        "auto", "pending" ou "rejected".
    """
    if score >= settings.match_auto_threshold:
        return "auto"
    if score >= settings.match_pending_threshold:
        return "pending"
    return "rejected"


def match(product, candidate, facts: dict | None = None) -> MatchResult:
    """Diz se o candidato é o mesmo produto.

    GTIN decide sozinho quando os dois têm. Senão, conflitos de atributos rejeitam; sem
    conflito, a nota vem da similaridade dos nomes, ajustada pela marca e pelo modelo.

    Args:
        product: Objeto com title, brand, model e gtin.
        candidate: Objeto com title, gtin e condition.
        facts: product_facts de todos os nomes do produto; sem ele, só o nome de
            `product`.

    Returns:
        A nota, a decisão e os motivos.
    """
    gtin_a = re.sub(r"\D", "", getattr(product, "gtin", None) or "")
    gtin_b = re.sub(r"\D", "", getattr(candidate, "gtin", None) or "")
    if gtin_a and gtin_b:
        if gtin_a.lstrip("0") == gtin_b.lstrip("0"):
            return MatchResult(1.0, "auto", ["GTIN igual"])
        return MatchResult(0.0, "rejected", ["GTIN diferente"])

    if (getattr(candidate, "condition", "new") or "new") != "new":
        return MatchResult(0.0, "rejected", ["não é novo"])

    facts = facts or product_facts([product])
    a, b = normalize(product.title), normalize(candidate.title)
    conflicts = _conflicts(facts, attributes(candidate.title))
    if not _same_model(product.title, candidate.title):
        conflicts.append("modelo diferente")
    accessory = set(FOR.findall(b)) & facts["category"] - facts["for"]
    if accessory:
        conflicts.append(f"acessório (para {', '.join(sorted(accessory))})")
    joined = "".join(words(candidate.title))
    missing = sorted(w for w in facts["common"] if w not in joined)
    if len(missing) * 2 > len(facts["common"]):
        conflicts.append(f"faltam palavras do produto ({', '.join(missing)})")
    if conflicts:
        return MatchResult(0.0, "rejected", conflicts)

    score = fuzz.token_set_ratio(_clean_words(a), _clean_words(b)) / 100
    reasons = [f"títulos {score:.0%} parecidos"]
    compact_b = b.replace(" ", "")
    brand = normalize(getattr(product, "brand", None))
    if brand:
        # "TPLink" junto ou "tp" e "link" em qualquer ordem ("Link TP", "TP-Link").
        words_b = set(b.replace(",", " ").split())
        brand_ok = brand.replace(" ", "") in compact_b or set(brand.split()) <= words_b
        score = 0.7 * score + 0.3 * brand_ok  # sem a marca nunca passa sozinho como "auto"
        reasons.append("marca confere" if brand_ok else "marca não aparece")
    model = re.sub(r"[^a-z0-9]", "", normalize(getattr(product, "model", None)))
    if len(model) >= 3:
        model_ok = model in re.sub(r"[^a-z0-9]", "", b)
        score = 0.7 * score + 0.3 * model_ok
        reasons.append("modelo confere" if model_ok else "modelo não aparece")
    score = round(score, 3)
    status = _status(score)
    if line := _other_line(product, candidate.title, facts):
        reasons.append(line)
        if status == "auto":
            status = "pending"
    if missing:
        reasons.append(f"sem {', '.join(missing)}")
        if len(missing) >= 2 and status == "auto":
            status = "pending"  # uma palavra faltando é comum; duas, a pessoa confirma
    return MatchResult(score, status, reasons)
