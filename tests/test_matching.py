from types import SimpleNamespace as P

import pytest

from app.services.matching import match, model_codes, pack_size

IPHONE = P(title="Apple iPhone 15 (128 GB) - Preto", brand="Apple", model=None, gtin=None)
AIRFRYER = P(
    title="Fritadeira Air Fryer Mondial Family AF-30 3,5L 110V", brand="Mondial", model="AF-30",
    gtin=None,
)  # fmt: skip
MOUSE = P(title="Mouse Gamer Logitech G203 RGB Preto", brand="Logitech", model="G203", gtin=None)
ROUTER = P(title="Roteador Tp-link Deco Be22 Mesh Wi-Fi 7", brand="TP-Link", model=None, gtin=None)
COOKTOP = P(title="Cooktop de Indução 5 Bocas Dako Select 220v Preto", brand="Dako", model=None,
            gtin=None)  # fmt: skip
OVEN = P(title="Forno Elétrico de Embutir Midea Touch Smart 80 Litros", brand="Midea", model=None,
         gtin=None)  # fmt: skip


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
        (MOUSE, c("Kit 2 Mouse Gamer Logitech G203 RGB Preto"), "auto"),  # kit: preço por unidade
        (MOUSE, c("Mouse Logitech G203 Lightsync RGB Preto Envio Imediato"), "auto"),
        (MOUSE, c("Mouse Gamer G203 RGB Preto"), "pending"),  # sem a marca: usuário confirma
        (MOUSE, c("Teclado Mecânico Redragon Kumara"), "rejected"),
        (ROUTER, c("Roteador Deco BE22 Link TP Mesh Wi Fi 7"), "auto"),  # marca em outra ordem
        (ROUTER, c("Roteador TPLink Deco BE22 Mesh Wi-Fi 7"), "auto"),  # marca junta
        (ROUTER, c("Roteador Wi-Fi 7 TP-Link Archer BE230 Dual Band"), "rejected"),  # outro modelo
        (ROUTER, c("Roteador Mesh TP-Link Deco Wi-Fi 7"), "auto"),  # sem código: não dá para dizer
        (ROUTER, c("Fonte para Roteador TP-Link Deco BE22"), "rejected"),  # acessório
        (ROUTER, c("Kit C/ 2 Roteador Mesh TP-Link Deco BE22 Wi-Fi 7"), "auto"),  # kit: ok
        (COOKTOP, c("Cooktop de Indução 4 Bocas Dako Select 220v Preto"), "rejected"),  # bocas
        (COOKTOP, c("Grade para Cooktop de Indução 5 Bocas Dako Select"), "rejected"),
        (COOKTOP, c("Cooktop Indução Dako Select 5 Bocas Ideal para Cozinha"), "auto"),
        (OVEN, c("Forno Elétrico para Embutir Midea 80L Touch Smart"), "auto"),  # não é acessório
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


@pytest.mark.parametrize(
    ("title", "units"),
    [
        ("Roteador Mesh TP-Link Deco BE22, Wi-Fi 7, Pack com 3 Unidades", 3),
        ("Deco BE22 Wi-Fi 7 Pack com 3", 3),  # o 7 do Wi-Fi não é a quantidade
        ("TP-Link Deco BE22 (2-Pack)", 2),
        ("Kit 2 Mouse Gamer Logitech", 2),
        ("Roteador Wireless TP-Link - Kit C/2, DECO BE22", 2),  # "c/" = "com"
        ("Kit C/ 2 Roteador Mesh TP-Link DECO BE22", 2),
        ("Roteador Wi-Fi 6 Pack", 0),  # pack sem número: quantidade não informada
        ("Cooktop 4 Bocas Electrolux", 1),
        ("Jogo de Panelas Tramontina 5 Peças", 1),  # um jogo só
    ],
)
def test_pack_size(title, units):
    assert pack_size(title) == units


def test_model_codes_leave_out_measures():
    title = "TV TCL 55P8K 4K 144Hz HDR10 Wi-Fi 6 128GB 220V 2.4GHz BE3600"
    assert model_codes(title) == {"55p8k", "be3600"}
    galaxy = P(title="Samsung Galaxy SM-A155M", brand="Samsung", model=None, gtin=None)
    assert match(galaxy, c("Celular Samsung Galaxy SMA155M")).status != "rejected"  # junto = igual


def test_singular_and_plural_count_as_the_same_word():
    portable = c("Cooktop de Indução Dako Portátil 1 Boca Preto 220v")
    assert match(COOKTOP, portable).reasons == ["número diferente (5 × 1 boca)"]
    assert match(COOKTOP, c("Cooktop Indução Dako Select 5 Boca 220v Preto")).status == "auto"
    stove = P(title="Fogão 4 Queimadores Inox Atlas", brand="Atlas", model=None, gtin=None)
    assert match(stove, c("Fogão Atlas 1 Queimador Inox")).status == "rejected"
