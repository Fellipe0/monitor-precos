"""Aeroportos para o formulário de voos: busca pelo nome da cidade, sem rede.

A lista (app/data/airports.csv, gerada por scripts/refresh_airports.py a partir da base
pública do OurAirports) vai dentro do app: a busca funciona offline e não gasta a cota da
SerpApi. Cidade com mais de um aeroporto aparece também inteira ("São Paulo (GRU, CGH)"), e
as cidades de fora mais procuradas aparecem pelo nome em português.
"""

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "airports.csv"

# Nome em português das cidades de fora que mais aparecem em viagem de quem mora no Brasil.
PT_NAMES = {
    "Lisbon": "Lisboa", "London": "Londres", "New York": "Nova York", "Rome": "Roma",
    "Madrid": "Madri", "Milan": "Milão", "Munich": "Munique", "Geneva": "Genebra",
    "Zurich": "Zurique", "Amsterdam": "Amsterdã", "Brussels": "Bruxelas",
    "Copenhagen": "Copenhague", "Athens": "Atenas", "Venice": "Veneza", "Florence": "Florença",
    "Naples": "Nápoles", "Seville": "Sevilha", "Prague": "Praga", "Vienna": "Viena",
    "Warsaw": "Varsóvia", "Moscow": "Moscou", "Istanbul": "Istambul", "Cairo": "Cairo",
    "Cape Town": "Cidade do Cabo", "Tokyo": "Tóquio", "Beijing": "Pequim",
    "Mexico City": "Cidade do México", "Asunción": "Assunção", "Montevideo": "Montevidéu",
    "Santiago": "Santiago", "Washington": "Washington", "Edinburgh": "Edimburgo",
    "Dublin": "Dublin", "Cologne": "Colônia", "Nice": "Nice", "Marseille": "Marselha",
    "Lyon": "Lyon", "Stockholm": "Estocolmo", "Berlin": "Berlim", "Barcelona": "Barcelona",
    "Frankfurt am Main": "Frankfurt", "Dubai": "Dubai", "Singapore": "Singapura",
    "Bangkok": "Bangcoc", "Philadelphia": "Filadélfia", "New Orleans": "Nova Orleans",
    "Havana": "Havana", "Panama City": "Cidade do Panamá", "Bogota": "Bogotá",
}  # fmt: skip
CODE = re.compile(r"[A-Z]{3}")
PARTICLES = re.compile(r"\b(De|Do|Da|Dos|Das)\b")


def _city(raw: str) -> str:
    """Nome da cidade como a pessoa escreve: sem o bairro entre parênteses e em português.

    Args:
        raw: Cidade como está na base ("Paris (Orly, Val-de-Marne)", "Rio De Janeiro").

    Returns:
        O nome limpo ("Paris", "Rio de Janeiro").
    """
    city = re.sub(r"\s*\(.*\)", "", raw).strip()
    city = PARTICLES.sub(lambda m: m.group(1).lower(), city)
    return PT_NAMES.get(city, city)


@dataclass(frozen=True)
class Place:
    """Uma escolha de origem ou destino: um aeroporto ou a cidade inteira.

    Attributes:
        name: Nome da cidade, em português quando conhecido.
        codes: Códigos IATA dos aeroportos (um, ou todos os da cidade).
        hint: Nome do aeroporto, ou "todos os aeroportos".
        country: Código do país (BR, PT...).
    """

    name: str
    codes: tuple[str, ...]
    hint: str
    country: str

    @property
    def label(self) -> str:
        """Texto da sugestão e do campo: "São Paulo (GRU, CGH)".

        Returns:
            O nome com os códigos entre parênteses.
        """
        return f"{self.name} ({', '.join(self.codes)})"


def _plain(text: str) -> str:
    """Texto sem acento, em minúsculas e sem pontuação, para comparar.

    Args:
        text: Texto qualquer.

    Returns:
        O texto simplificado.
    """
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


@dataclass(frozen=True)
class _Entry:
    """Uma linha da busca: o lugar e os textos em que a busca procura.

    Attributes:
        place: O lugar.
        names: Nomes simplificados (cidade, cidade em inglês, aeroporto, palavras-chave).
        rank: Desempate: cidade inteira antes, aeroporto grande antes de médio.
    """

    place: Place
    names: tuple[str, ...]
    rank: int


@cache
def _entries() -> tuple[_Entry, ...]:
    """Lê a lista de aeroportos e monta as cidades com mais de um aeroporto.

    Returns:
        Todas as entradas da busca.
    """
    with DATA.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    entries, cities = [], {}
    for row in rows:
        city = _city(row["city"]) or row["name"]
        place = Place(city, (row["iata"],), row["name"], row["country"])
        names = (_plain(city), _plain(row["city"]), _plain(row["name"]), _plain(row["keywords"]))
        entries.append(_Entry(place, names, 2 if row["size"] == "L" else 3))
        if row["city"]:
            key = (_plain(city), row["country"])
            cities.setdefault(key, []).append((row["size"], place, names[:2]))
    for group in cities.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda item: (item[0], item[1].codes))  # grande antes de médio
        first = group[0][1]
        place = Place(first.name, tuple(p.codes[0] for _, p, _ in group), "todos os aeroportos",
                      first.country)  # fmt: skip
        entries.append(_Entry(place, group[0][2], 1))
    return tuple(entries)


def _score(entry: _Entry, query: str) -> int | None:
    """Quanto a entrada combina com o que foi digitado (menor é melhor).

    Args:
        entry: Entrada da busca.
        query: Texto digitado, simplificado.

    Returns:
        0 código exato, 1 nome da cidade começa igual, 2 alguma palavra começa igual, 3 contém;
        None se não combina.
    """
    if len(entry.place.codes) == 1 and query == entry.place.codes[0].lower():
        return 0
    if any(name.startswith(query) for name in entry.names[:2]):
        return 1
    words = (word for name in entry.names for word in name.split())
    if any(word.startswith(query) for word in words):
        return 2
    if any(query in name for name in entry.names):
        return 3
    return None


def search(text: str, limit: int = 8) -> list[Place]:
    """Sugestões para o que a pessoa digitou: cidade, aeroporto ou código.

    Args:
        text: Texto digitado.
        limit: Máximo de sugestões.

    Returns:
        As sugestões, as melhores primeiro.
    """
    query = _plain(text)
    if not query:
        return []
    found = []
    for entry in _entries():
        score = _score(entry, query)
        if score is not None:
            found.append((score, entry.rank, entry.place.name, entry.place.codes, entry.place))
    found.sort(key=lambda item: item[:4])
    return [item[-1] for item in found[:limit]]


def by_code(code: str) -> Place | None:
    """O aeroporto do código IATA.

    Args:
        code: Código IATA.

    Returns:
        O aeroporto, ou None se o código não está na lista.
    """
    for entry in _entries():
        if entry.place.codes == (code.upper(),):
            return entry.place
    return None


def resolve(text: str) -> Place | None:
    """Transforma o que está no campo em um lugar.

    Aceita a sugestão escolhida ("São Paulo (GRU, CGH)"), um código ("GRU") ou só o nome da
    cidade (fica a primeira sugestão).

    Args:
        text: Texto do campo.

    Returns:
        O lugar, ou None se nada combina.
    """
    text = text.strip()
    if found := re.fullmatch(r"(.+?)\s*\(([A-Za-z,\s]+)\)", text):
        codes = tuple(CODE.findall(found.group(2).upper()))
        places = [by_code(code) for code in codes]
        if not codes or None in places:
            return None
        first = places[0]
        hint = first.hint if len(codes) == 1 else "todos os aeroportos"
        return Place(found.group(1).strip(), codes, hint, first.country)
    results = search(text, limit=1)
    return results[0] if results else None
