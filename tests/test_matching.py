"""Testes da comparação de produtos (é o mesmo produto?)."""

from types import SimpleNamespace as P

import pytest

from app.services.matching import match, model_codes, pack_size, product_facts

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
    """Candidato de teste.

    Args:
        title: Nome do anúncio.
        gtin: Código de barras.
        condition: Estado do produto.

    Returns:
        O candidato.
    """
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
    """Casos reais de anúncios: cada par tem a decisão esperada."""
    result = match(product, candidate)
    assert result.status == expected, (result.score, result.reasons)


def test_same_gtin_wins_over_title():
    """GTIN igual decide, mesmo com nomes diferentes."""
    product = P(title="Fone JBL", brand="JBL", model=None, gtin="06925281974571")
    result = match(product, c("Headphone qualquer nome", gtin="6925281974571"))
    assert (result.status, result.score) == ("auto", 1.0)


def test_different_gtin_rejects():
    """GTIN diferente rejeita, mesmo com o mesmo nome."""
    product = P(title="Fone JBL Tune 520BT", brand="JBL", model=None, gtin="6925281974571")
    assert match(product, c("Fone JBL Tune 520BT", gtin="6925281999999")).status == "rejected"


def test_different_liters_is_not_the_same_oven():
    """Forno de outra capacidade não é o mesmo produto."""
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
    """A quantidade do anúncio sai do nome (pack, kit, unidades)."""
    assert pack_size(title) == units


def test_model_codes_leave_out_measures():
    """Códigos de modelo não incluem medidas e padrões."""
    title = "TV TCL 55P8K 4K 144Hz HDR10 Wi-Fi 6 128GB 220V 2.4GHz BE3600"
    assert model_codes(title) == {"55p8k", "be3600"}
    galaxy = P(title="Samsung Galaxy SM-A155M", brand="Samsung", model=None, gtin=None)
    assert match(galaxy, c("Celular Samsung Galaxy SMA155M")).status != "rejected"  # junto = igual


def test_singular_and_plural_count_as_the_same_word():
    """Singular e plural contam como a mesma palavra ("1 boca" × "5 bocas")."""
    portable = c("Cooktop de Indução Dako Portátil 1 Boca Preto 220v")
    assert match(COOKTOP, portable).reasons == ["número diferente (5 × 1 boca)"]
    assert match(COOKTOP, c("Cooktop Indução Dako Select 5 Boca 220v Preto")).status == "auto"
    stove = P(title="Fogão 4 Queimadores Inox Atlas", brand="Atlas", model=None, gtin=None)
    assert match(stove, c("Fogão Atlas 1 Queimador Inox")).status == "rejected"


def named(title, brand=None):
    """Produto de teste só com nome e marca.

    Args:
        title: Nome do produto.
        brand: Marca.

    Returns:
        O produto.
    """
    return P(title=title, brand=brand, model=None, gtin=None)


@pytest.mark.parametrize(
    ("product", "candidate", "reason"),
    [
        ("Garrafa Térmica Stanley 500ml", "Garrafa Térmica Stanley 750ml", "500ml × 750ml"),
        ("Whey Protein Growth 1kg", "Whey Protein Growth 900g", "1kg × 900g"),
        ("Liquidificador Philco 1000W", "Liquidificador Philco 1200W", "1000W × 1200W"),
        ("Power Bank Xiaomi 10000mAh", "Power Bank Xiaomi 20.000 mAh", "10000mAh × 20000mAh"),
        ("Monitor Gamer LG 27 144Hz", "Monitor Gamer LG 27 240Hz", "144Hz × 240Hz"),
        (
            "Ar Condicionado Split LG 9000 BTUs",
            "Ar Condicionado Split LG 12000BTU",
            "9000BTU × 12000BTU",
        ),
        ('Smart TV LG 55" 4K UHD', 'Smart TV LG 65" 4K UHD', '55" × 65"'),
        ("Smart TV LG 55 Polegadas 4K", "Smart TV LG 65pol 4K", '55" × 65"'),
        ("Galaxy A15 Samsung 8GB RAM 256GB", "Galaxy A15 Samsung 4GB RAM 256GB", "4GB"),
    ],
)
def test_different_measure_is_another_product(product, candidate, reason):
    """Medida diferente é outro produto."""
    result = match(named(product), c(candidate))
    assert result.status == "rejected", result.reasons
    assert any(reason in r for r in result.reasons), result.reasons


@pytest.mark.parametrize(
    ("product", "candidate"),
    [
        ("Garrafa Térmica Stanley 1L", "Garrafa Térmica Stanley 1000ml"),  # mesma medida
        ("Whey Protein Growth 1kg", "Whey Protein Growth 1.000g"),
        ("Galaxy A15 Samsung 8GB RAM 256GB", "Galaxy A15 Samsung 256GB"),  # RAM não dita
        (
            "Geladeira Brastemp Frost Free 375 Litros Inox",
            "Geladeira Brastemp Frost Free 375L Inox 90L",
        ),
        ("Liquidificador Philco 1000W", "Liquidificador Philco 1,0kW"),
    ],
)
def test_same_measure_in_another_unit_still_matches(product, candidate):
    """A mesma medida em outra unidade continua batendo."""
    result = match(named(product), c(candidate))
    assert result.status == "auto", result.reasons


def test_gas_cooktop_is_not_the_induction_one():
    """Cooktop a gás não é o de indução."""
    result = match(COOKTOP, c("Cooktop 5 Bocas a Gás Dako Select Preto 220v"))
    assert result.status == "rejected" and "gás × indução" in result.reasons
    electric = c("Cooktop de Indução Elétrico Dako Select 5 Bocas Preto 220v")
    assert match(COOKTOP, electric).status == "auto"  # indução é elétrico


@pytest.mark.parametrize(
    "candidate",
    ["Capa Apple iPhone 15 Preto", "Película de Vidro iPhone 15", "Capinha iPhone 15 Preta"],
)
def test_accessory_named_first_is_not_the_product(candidate):
    """Acessório nomeado primeiro ("Capa iPhone") não é o produto."""
    result = match(IPHONE, c(candidate))
    assert result.status == "rejected" and result.reasons[0].startswith("acessório")


def test_accessory_word_the_product_also_has_is_fine():
    """Palavra de acessório que o próprio produto tem não atrapalha."""
    case = named("Capa Apple iPhone 15 Silicone Preta", "Apple")
    assert match(case, c("Capa de Silicone Apple iPhone 15 Preta")).status == "auto"


@pytest.mark.parametrize(
    "candidate",
    [
        "Apple iPhone 15 128GB Preto Mostruário",
        "Apple iPhone 15 128GB Preto Open Box",
        "Apple iPhone 15 128GB Preto com Defeito",
    ],
)
def test_display_open_box_or_broken_is_not_new(candidate):
    """Vitrine, caixa aberta ou com defeito não é novo."""
    assert match(IPHONE, c(candidate)).status == "rejected"


def test_variant_one_product_name_leaves_out_is_optional():
    """Versão que só um dos nomes do produto diz é opcional."""
    names = [
        named("Lava Louças 14 Serviços Touch Plus Cinza Midea - 220v"),
        named("LAVA-LOUCAS MIDEA 14 SERVICOS CINZA 220V"),
    ]
    facts = product_facts(names)
    candidate = c("Lava Louças Midea 14 Serviços Cinza 220V")
    assert max(match(n, candidate, facts).score for n in names) >= 0.85
    assert all(match(n, c("Lava Louças Midea 14 Serviços Cinza 220V Pro"), facts).status
               == "rejected" for n in names)  # fmt: skip


def test_galaxy_fe_is_another_version():
    """Galaxy S23 FE é outra versão do S23."""
    s23 = named("Samsung Galaxy S23 128GB", "Samsung")
    assert match(s23, c("Samsung Galaxy S23 FE 128GB")).status == "rejected"


def test_other_product_line_of_the_brand_needs_confirmation():
    """Outra linha da mesma marca espera confirmação."""
    result = match(COOKTOP, c("Cooktop de Indução Dako Supreme 5 Bocas Preto 220v"))
    assert result.status == "pending" and "linha diferente (select × supreme)" in result.reasons
    assert match(COOKTOP, c("Dako Cooktop Indução Select 5 Bocas Preto 220v")).status == "auto"
