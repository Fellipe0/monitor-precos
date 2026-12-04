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
VARIANTS = {"pro", "max", "plus", "mini", "ultra", "lite", "slim", "air"}
USED = re.compile(r"\b(usad[oa]s?|seminov[oa]|recondicionad[oa]|vitrine|refurbished|outlet)\b")
CAPACITY = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(gb|tb)\b")
LITERS = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(?:l|lt|lts|litros?)\b")  # forno, geladeira…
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
    "ano", "anos", "vezes",
}  # fmt: skip
# "Grade para cooktop", "Fonte p/ roteador": acessório do produto, não o produto.
FOR = re.compile(r"\b(?:para|p|compativel(?: com)?)\s+([a-z][a-z0-9]*)")
# Medida, não modelo: "128gb", "80l", "220v", "5ghz", "144hz", "48mp", "1080p", "13700k".
MEASURE = re.compile(
    r"\d+(?:gb|tb|mb|l|lt|lts|litros?|v|w|kw|ghz|mhz|hz|mah|mp|pol|k|p|mm|cm|m|kg|g|ml|btu|x|un)"
)


@dataclass
class MatchResult:
    score: float
    status: str  # auto | pending | rejected
    reasons: list[str] = field(default_factory=list)


def normalize(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.,]+", " ", text)).strip()


def _clean_words(norm: str) -> str:
    """Texto para a similaridade: sem palavras genéricas, "128 gb" = "128gb", black = preto."""
    norm = re.sub(r"(\d+(?:[.,]\d+)?)\s+(gb|tb|v|l|w|mah|mp|pol)\b", r"\1\2", norm)
    words = (COLOR_ALIASES.get(w, w) for w in norm.replace(",", " ").split())
    return " ".join(w for w in words if w not in GENERIC_WORDS)


def words(title: str | None) -> list[str]:
    """Palavras que importam no nome: sem genéricas, "80 litros" = "80l", "128 gb" = "128gb"."""
    norm = re.sub(r"(\d+(?:[.,]\d+)?)\s*(?:litros?|lts?)\b", r"\1l", normalize(title))
    return _clean_words(norm).split()


def _gb(number: str, unit: str) -> float:
    value = float(number.replace(",", "."))
    return value * 1024 if unit == "tb" else value


def pack_size(title: str | None) -> int:
    """Quantas unidades o anúncio vende: "Pack com 3 Unidades" = 3, "2-Pack" = 2, sem nada = 1,
    "kit"/"pack" sem número = 0 (quantidade não informada)."""
    norm = normalize(title)
    for pattern in PACK:
        if found := pattern.search(norm):
            return int(found.group(1))
    if found := PACK_RAW.search((title or "").lower()):
        return int(found.group(1))
    return 0 if KIT_WORD.search(norm) else 1


def model_codes(title: str | None) -> set[str]:
    """Códigos de modelo no nome: palavra com letra e número ("BE22", "IE60P", "G203"), fora
    medidas e padrões ("wifi6", "hdr10", "usb3")."""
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
    """Os dois nomes trazem código de modelo e nenhum aparece no outro ("BE22" × "Archer BE230"):
    é outro produto. Junto e sem símbolo, "SM-A155M" = "SMA155M"."""
    codes_a, codes_b = model_codes(a), model_codes(b)
    if not codes_a or not codes_b:
        return True  # sem código num dos nomes: não dá para dizer
    compact_a, compact_b = (re.sub(r"[^a-z0-9]", "", normalize(t)) for t in (a, b))
    return any(c in compact_b for c in codes_a) or any(c in compact_a for c in codes_b)


def _singular(word: str) -> str:
    """Mesma palavra no singular e no plural: "5 bocas" × "1 boca", "2 botões" × "1 botão",
    "4 queimadores" × "1 queimador"."""
    if word.endswith("oes"):
        return word[:-3] + "ao"
    if re.search(r"[rzl]es$", word):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def attributes(title: str) -> dict:
    norm = normalize(title)
    words = {COLOR_ALIASES.get(w, w) for w in norm.replace(",", " ").replace(".", " ").split()}
    voltages = set()
    for match in VOLTAGE.finditer(norm):
        voltages.add({"127": "110"}.get(match.group(1), match.group(1)) or "bivolt")
    counts: dict[str, set[str]] = {}
    for number, word in COUNT.findall(PACK[0].sub(" ", norm)):  # sem o "kit com 2"
        if word not in COUNT_SKIP:
            counts.setdefault(_singular(word), set()).add(number)
    return {
        "counts": counts,
        "capacity": max((_gb(n, u) for n, u in CAPACITY.findall(norm)), default=None),
        "liters": max((float(n.replace(",", ".")) for n in LITERS.findall(norm)), default=None),
        "voltage": voltages,
        "colors": words & COLORS,
        "variants": words & VARIANTS,
        "used": bool(USED.search(norm)),
    }


def _conflicts(a: dict, b: dict) -> list[str]:
    reasons = []
    if a["capacity"] and b["capacity"] and a["capacity"] != b["capacity"]:
        reasons.append(f"capacidade diferente ({a['capacity']:g}GB × {b['capacity']:g}GB)")
    if a["liters"] and b["liters"] and a["liters"] != b["liters"]:
        reasons.append(f"capacidade diferente ({a['liters']:g}L × {b['liters']:g}L)")
    if a["voltage"] and b["voltage"] and not a["voltage"] & b["voltage"]:
        reasons.append("voltagem diferente")
    if a["colors"] and b["colors"] and not a["colors"] & b["colors"]:
        reasons.append("cor diferente")
    if a["variants"] != b["variants"]:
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
    """O que os nomes do produto (o próprio e os links) dizem juntos: um nome sem voltagem não
    deixa passar outra voltagem que outro nome diz. Também as primeiras palavras de cada nome (o
    que o produto é, para achar "X para cooktop") e, com 2 nomes ou mais, as palavras que todos
    têm (o que todo vendedor escreve)."""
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
    return {
        "capacity": next((a["capacity"] for a in each if a["capacity"]), None),
        "liters": next((a["liters"] for a in each if a["liters"]), None),
        "voltage": set().union(*(a["voltage"] for a in each)),
        "colors": set().union(*(a["colors"] for a in each)),
        "variants": set().union(*(a["variants"] for a in each)),
        "used": each[0]["used"],
        "counts": counts,
        "category": category,
        "for": {w for t in titles for w in FOR.findall(normalize(t))},  # o produto é acessório
        "common": set.intersection(*word_sets) if len(word_sets) > 1 else set(),
    }


def _status(score: float) -> str:
    if score >= settings.match_auto_threshold:
        return "auto"
    if score >= settings.match_pending_threshold:
        return "pending"
    return "rejected"


def match(product, candidate, facts: dict | None = None) -> MatchResult:
    """`product` e `candidate` só precisam de title, brand, model e gtin (candidate: condition).
    `facts`: product_facts de todos os nomes do produto; sem ele, só o nome de `product`."""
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
    if missing:
        reasons.append(f"sem {', '.join(missing)}")
        if len(missing) >= 2 and status == "auto":
            status = "pending"  # uma palavra faltando é comum; duas, a pessoa confirma
    return MatchResult(score, status, reasons)
