from types import SimpleNamespace as P

import pytest

from app.services.matching import match

IPHONE = P(title="Apple iPhone 15 (128 GB) - Preto", brand="Apple", model=None, gtin=None)
AIRFRYER = P(
    title="Fritadeira Air Fryer Mondial Family AF-30 3,5L 110V", brand="Mondial", model="AF-30",
    gtin=None,
)  # fmt: skip
MOUSE = P(title="Mouse Gamer Logitech G203 RGB Preto", brand="Logitech", model="G203", gtin=None)


def c(title, gtin=None, condition="new"):
    return P(title=title, gtin=gtin, condition=condition)


@pytest.mark.parametrize(
    ("product", "candidate", "expected"),
    [
        (IPHONE, c("Smartphone Apple iPhone 15 128GB Preto 5G Câmera 48MP"), "auto"),
        (IPHONE, c("iPhone 15 Apple 128GB Black"), "auto"),  # cor em inglês = mesma cor
        (IPHONE, c("Apple iPhone 15 256GB Preto"), "rejected"),  # capacidade
        (IPHONE, c("Apple iPhone 15 Pro 128GB Preto"), "rejected"),  # versão
        (IPHONE, c("Apple iPhone 15 128GB Azul"), "rejected"),  # cor
        (IPHONE, c("iPhone 15 128GB Preto Seminovo"), "rejected"),  # usado no título
        (IPHONE, c("Apple iPhone 15 128GB Preto", condition="used"), "rejected"),
        (AIRFRYER, c("Air Fryer Mondial AF-30 Family 3,5 Litros 127V Original"), "auto"),
        (AIRFRYER, c("Fritadeira Air Fryer Mondial AF-30 3,5L 220V"), "rejected"),  # voltagem
        (MOUSE, c("Kit 2 Mouse Gamer Logitech G203 RGB Preto"), "rejected"),  # kit
        (MOUSE, c("Mouse Logitech G203 Lightsync RGB Preto Envio Imediato"), "auto"),
        (MOUSE, c("Mouse Gamer G203 RGB Preto"), "pending"),  # sem a marca: usuário confirma
        (MOUSE, c("Teclado Mecânico Redragon Kumara"), "rejected"),
    ],
)
def test_match_table(product, candidate, expected):
    result = match(product, candidate)
    assert result.status == expected, (result.score, result.reasons)


def test_same_gtin_wins_over_title():
    product = P(title="Fone JBL", brand="JBL", model=None, gtin="06925281974571")
    result = match(product, c("Headphone qualquer nome", gtin="6925281974571"))
    assert (result.status, result.score) == ("auto", 1.0)


def test_different_gtin_rejects():
    product = P(title="Fone JBL Tune 520BT", brand="JBL", model=None, gtin="6925281974571")
    assert match(product, c("Fone JBL Tune 520BT", gtin="6925281999999")).status == "rejected"


def test_different_liters_is_not_the_same_oven():
    product = P(title="Forno Elétrico de Embutir 80L Touch Smart Midea", brand="Midea",
                model=None, gtin=None)  # fmt: skip
    result = match(product, P(title="Forno Elétrico de Embutir 68L Midea, 220V"))
    assert result.status == "rejected" and "80L × 68L" in result.reasons[0]
    same = P(title="Forno Elétrico Embutir Midea 80 Litros Touch Smart")
    assert match(product, same).status != "rejected"
