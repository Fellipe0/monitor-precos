"""Busca de aeroportos pelo nome da cidade, sem rede e sem gastar busca da SerpApi."""

from app.services import airports


def test_city_with_several_airports_comes_first_with_all_codes() -> None:
    """Digitar a cidade traz primeiro a cidade inteira, com todos os aeroportos dela."""
    first = airports.search("São Paulo")[0]
    assert first.name == "São Paulo"
    assert set(first.codes) >= {"GRU", "CGH"}
    assert first.label == f"São Paulo ({', '.join(first.codes)})"


def test_search_ignores_accents_and_case() -> None:
    """Sem acento e em minúsculas acha do mesmo jeito."""
    assert airports.search("sao paulo")[0].name == "São Paulo"


def test_foreign_city_is_found_by_its_portuguese_name() -> None:
    """Lisboa, Londres e Nova York aparecem pelo nome em português."""
    assert airports.search("Lisboa")[0].label == "Lisboa (LIS)"
    assert airports.search("londres")[0].name == "Londres"
    assert "JFK" in airports.search("Nova York")[0].codes


def test_iata_code_finds_the_airport_itself() -> None:
    """O código do aeroporto traz o próprio aeroporto primeiro."""
    first = airports.search("cgh")[0]
    assert first.codes == ("CGH",)
    assert first.name == "São Paulo"
    assert "Congonhas" in first.hint


def test_search_returns_at_most_the_limit() -> None:
    """A lista de sugestões tem no máximo o limite pedido."""
    assert len(airports.search("a", limit=5)) == 5
    assert airports.search("") == []


def test_resolve_accepts_the_chosen_label_a_code_or_a_city() -> None:
    """O formulário aceita a sugestão escolhida, o código ou só o nome da cidade."""
    assert airports.resolve("São Paulo (GRU, CGH)").codes == ("GRU", "CGH")
    assert airports.resolve("lis").codes == ("LIS",)
    assert airports.resolve("Lisboa").codes == ("LIS",)
    assert airports.resolve("Cidade que não existe") is None
    assert airports.resolve("  ") is None


def test_resolve_ignores_unknown_codes_in_the_label() -> None:
    """Código que não existe na lista não passa, mesmo dentro dos parênteses."""
    assert airports.resolve("Lugar (XXZ)") is None
