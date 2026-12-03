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
KIT = re.compile(r"\bkit\s*(?:com\s*)?(\d+)\b|\b(\d+)\s*(?:unidades?|unid|un|pecas|pcs)\b|\bkit\b")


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


def _gb(number: str, unit: str) -> float:
    value = float(number.replace(",", "."))
    return value * 1024 if unit == "tb" else value


def attributes(title: str) -> dict:
    norm = normalize(title)
    words = {COLOR_ALIASES.get(w, w) for w in norm.replace(",", " ").replace(".", " ").split()}
    voltages = set()
    for match in VOLTAGE.finditer(norm):
        voltages.add({"127": "110"}.get(match.group(1), match.group(1)) or "bivolt")
    kit = 1
    for match in KIT.finditer(norm):
        kit = int(match.group(1) or match.group(2) or 0) or 2  # "kit" sozinho: mais de 1
        break
    return {
        "capacity": max((_gb(n, u) for n, u in CAPACITY.findall(norm)), default=None),
        "liters": max((float(n.replace(",", ".")) for n in LITERS.findall(norm)), default=None),
        "voltage": voltages,
        "colors": words & COLORS,
        "variants": words & VARIANTS,
        "kit": kit,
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
    if a["kit"] != b["kit"]:
        reasons.append("quantidade/kit diferente")
    if a["used"] != b["used"]:
        reasons.append("usado/recondicionado")
    return reasons


def _status(score: float) -> str:
    if score >= settings.match_auto_threshold:
        return "auto"
    if score >= settings.match_pending_threshold:
        return "pending"
    return "rejected"


def match(product, candidate) -> MatchResult:
    """`product` e `candidate` só precisam de title, brand, model e gtin (candidate: condition)."""
    gtin_a = re.sub(r"\D", "", getattr(product, "gtin", None) or "")
    gtin_b = re.sub(r"\D", "", getattr(candidate, "gtin", None) or "")
    if gtin_a and gtin_b:
        if gtin_a.lstrip("0") == gtin_b.lstrip("0"):
            return MatchResult(1.0, "auto", ["GTIN igual"])
        return MatchResult(0.0, "rejected", ["GTIN diferente"])

    if (getattr(candidate, "condition", "new") or "new") != "new":
        return MatchResult(0.0, "rejected", ["não é novo"])

    conflicts = _conflicts(attributes(product.title), attributes(candidate.title))
    if conflicts:
        return MatchResult(0.0, "rejected", conflicts)

    a, b = normalize(product.title), normalize(candidate.title)
    score = fuzz.token_set_ratio(_clean_words(a), _clean_words(b)) / 100
    reasons = [f"títulos {score:.0%} parecidos"]
    compact_b = b.replace(" ", "")
    brand = normalize(getattr(product, "brand", None))
    if brand:
        brand_ok = brand.replace(" ", "") in compact_b
        score = 0.7 * score + 0.3 * brand_ok  # sem a marca nunca passa sozinho como "auto"
        reasons.append("marca confere" if brand_ok else "marca não aparece")
    model = re.sub(r"[^a-z0-9]", "", normalize(getattr(product, "model", None)))
    if len(model) >= 3:
        model_ok = model in re.sub(r"[^a-z0-9]", "", b)
        score = 0.7 * score + 0.3 * model_ok
        reasons.append("modelo confere" if model_ok else "modelo não aparece")
    score = round(score, 3)
    return MatchResult(score, _status(score), reasons)
