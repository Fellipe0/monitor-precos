import { describe, expect, it } from "vitest";
import {
  addScreen, deviation, esc, flightScreen, flightsScreen, listScreen, nav, pairingScreen, paxText, productScreen,
  settingsScreen, storesScreen, trashScreen,
} from "../src/views.js";

const product = {
  id: 3,
  title: "Cooktop <indução>",
  image: "https://img/x.jpg",
  status: "monitoring",
  best: { price: "1899.90", store: "Kabum", url: "https://kabum/x" },
  reference: "2000.00",
  deviation: "-5.0",
  typical: ["1800.00", "2200.00"],
  threshold: "5",
  offers: [
    { store: "Kabum", price: "1899.90", url: "https://kabum/x", deviation: "-5.0", checked_at: 1_800_000_000 - 600 },
    { store: "Loja má", price: "2100.00", url: "javascript:alert(1)", deviation: "5.0", checked_at: null },
  ],
  history: [
    { d: "2026-12-01", avg: "2000.00", best: "1950.00" },
    { d: "2026-12-02", avg: "1990.00", best: "1899.90" },
  ],
};

describe("lista", () => {
  it("mostra cada produto no cartão do PC: menor preço, loja, desvio, valor médio e alerta", () => {
    const html = listScreen({ products: [product], last_check_at: 1_800_000_000 }, {});
    expect(html).toContain('class="row-card"');
    expect(html).toContain("Cooktop &lt;indução&gt;");
    expect(html).toMatch(/Menor preço.*R\$\s1\.899,90/s);
    expect(html).toContain("Kabum");
    expect(html).toContain('<span class="dev dev-below"');
    expect(html).toContain("−5,0%");
    expect(html).toMatch(/Valor médio.*R\$\s2\.000,00.*alerta em R\$\s1\.900,00/s);
    expect(html).toContain('href="#/p/3"');
  });

  it("separa monitorando de sem monitorar, como no PC", () => {
    const html = listScreen({ products: [product, { ...product, id: 4, title: "Parado", status: "paused" }] }, {});
    expect(html).toMatch(/Monitorando.*Cooktop.*Sem monitorar.*Parado/s);
    expect(html).toContain('class="row-card is-off"');
  });

  it("desvio como o do PC: abaixo verde, na média cinza, acima vermelho", () => {
    expect(deviation("-8.26")).toContain("dev-below");
    expect(deviation("-8.26")).toContain("−8,3%");
    expect(deviation("0.4")).toContain("dev-avg");
    expect(deviation("2.7")).toContain("+2,7%");
    expect(deviation(null)).toBe("");
  });

  it("oferece ativar os alertas quando estão desligados", () => {
    expect(listScreen({ products: [] }, { alertsBanner: true })).toContain("Ativar alertas");
    expect(listScreen({ products: [] }, { alertsBanner: false })).not.toContain("Ativar alertas");
  });
});

describe("página do produto", () => {
  it("tem ofertas, valor médio, faixa do Google, gatilho do alerta e gráfico", () => {
    const html = productScreen(product, 1_800_000_000);
    expect(html).toContain("Abrir loja");
    expect(html).toContain('class="panel hero"');
    expect(html).toMatch(/Valor médio.*R\$\s2\.000,00/s);
    expect(html).toMatch(/Google: normalmente.*R\$\s1\.800,00–R\$\s2\.200,00/s);
    expect(html).toMatch(/Alerta.*R\$\s1\.900,00.*5,0% abaixo do valor médio/s);
    expect(html).toContain('class="table-stack offers"');
    expect(html).toContain("há 10 min");
    expect(html).toContain("<svg");
  });

  it("gráfico com os períodos do PC; Tudo vem marcado", () => {
    const html = productScreen({ ...product, chart_store: "Menor preço do dia" }, 1_800_000_000);
    expect(html).toContain('data-period="7"');
    expect(html).toMatch(/class="period on" data-period="all"/);
    expect(html).toContain("Menor preço do dia"); // a linha que abre é o menor preço de cada dia, como no PC
  });

  it("período de 7 dias deixa de fora os dias antigos", () => {
    const now = Date.parse("2026-12-08T12:00:00Z") / 1000;
    const history = [
      { d: "2026-11-01", avg: "2000.00", best: "1000.00" },
      { d: "2026-12-07", avg: "2000.00", best: "1950.00" },
      { d: "2026-12-08", avg: "1990.00", best: "1899.90" },
    ];
    expect(productScreen({ ...product, history }, now, "all")).toContain("R$ 1.000");
    expect(productScreen({ ...product, history }, now, "7")).not.toContain("R$ 1.000");
  });

  it("link que não é http(s) não vira botão", () => {
    expect(productScreen(product)).not.toContain("javascript:");
  });

  it("produto que sumiu do PC", () => {
    expect(productScreen(undefined)).toContain("não encontrado");
  });
});

describe("gráfico por loja", () => {
  const byStore = {
    ...product,
    chart_store: "Menor preço do dia",
    chart_stores: ["Kabum", "Amazon"],
    history: [
      { d: "2026-12-01", avg: "2000.00", best: "1950.00", s: ["1950.00", "2100.00"] },
      { d: "2026-12-02", avg: "1990.00", best: "1899.90", s: ["1899.90", null] },
    ],
  };

  it("abre com o menor preço e a média; o botão Por loja troca para uma linha por loja", () => {
    const html = productScreen(byStore, 1_800_000_000);
    expect(html).toContain('data-chart-view="lowest" aria-pressed="true"');
    expect(html).toContain('data-chart-view="stores" aria-pressed="false"');
    expect(html).toContain("Por loja");
    expect(html).toContain("line line-best");
    expect(html).not.toContain("line line-s1");
    const stores = productScreen(byStore, 1_800_000_000, "all", "stores");
    expect(stores).toContain("line line-s1");
    expect(stores).not.toContain("line line-best");
    expect(stores).toContain('data-chart-view="stores" aria-pressed="true"');
  });

  it("sem lojas no histórico (PC antigo), não tem o botão", () => {
    expect(productScreen(product, 1_800_000_000)).not.toContain("Por loja");
  });
});

describe("adicionar produto", () => {
  it("a lista tem o botão para adicionar", () => {
    expect(listScreen({ products: [] }, {})).toContain('href="#/add"');
  });

  it("tela com o campo do link, dizendo que com o PC desligado o produto fica guardado", () => {
    const html = addScreen({});
    expect(html).toContain('id="add-url"');
    expect(html).toContain("Adicionar");
    expect(html).toMatch(/PC.*desligado.*guardado/s);
    expect(html).not.toContain('id="add-title"');
  });

  it("loja que não mostra o nome: pede o nome", () => {
    const html = addScreen({ url: "https://meli.la/x", needsTitle: true, error: "Esta loja não mostra o nome: digite." });
    expect(html).toContain('id="add-title"');
    expect(html).toContain('value="https://meli.la/x"');
    expect(html).toContain("não mostra o nome");
  });

  it("enquanto o PC lê o link, o botão fica parado", () => {
    expect(addScreen({ busy: true })).toMatch(/disabled/);
    expect(addScreen({ busy: true })).toContain("O PC está lendo o link");
  });

  it("link com aspas não quebra o campo", () => {
    expect(addScreen({ url: 'https://x/"><script>' })).not.toContain("<script>");
  });
});

describe("cadastros esperando o PC", () => {
  const waiting = { req: "a1", kind: "product", url: "https://www.kabum.com.br/p/1", title: null, at: 1_800_000_000 };

  it("aparecem no topo da lista, com o nome e a opção de remover", () => {
    const html = listScreen({ products: [product] }, { queue: [waiting] });
    expect(html).toContain("Aguardando o PC");
    expect(html).toContain("kabum.com.br");
    expect(html).toContain('data-remove="a1"');
    expect(html.indexOf("Aguardando o PC")).toBeLessThan(html.indexOf("Cooktop"));
  });

  it("sem nada esperando, a seção não aparece", () => {
    expect(listScreen({ products: [] }, { queue: [] })).not.toContain("Aguardando o PC");
  });

  it("recusado pelo PC mostra o motivo e deixa corrigir", () => {
    const html = listScreen({ products: [] }, { queue: [{ ...waiting, error: "Link <inválido>" }] });
    expect(html).toContain("Link &lt;inválido&gt;");
    expect(html).toContain('data-edit="a1"');
  });

  it("PC que ainda não sabe fazer o cadastro: mostra o recado, sem tratar como erro", () => {
    const html = listScreen({ products: [] }, { queue: [{ ...waiting, note: "Atualize o PC" }] });
    expect(html).toContain("Atualize o PC");
    expect(html).not.toContain('data-edit="a1"');
  });

  it("aparecem mesmo antes da primeira lista chegar do PC", () => {
    expect(listScreen(null, { queue: [waiting] })).toContain("Aguardando o PC");
  });
});

describe("menu", () => {
  it("tem as abas do PC que existem no celular, sem Aparelhos nem Outro PC", () => {
    const html = nav("#/");
    const labels = [...html.matchAll(/nav-label">([^<]+)</g)].map((m) => m[1]);
    expect(labels).toEqual(["Produtos", "Voos", "Lojas", "Lixeira", "Ajustes"]);
    expect(html).not.toContain("Aparelhos");
    expect(html).not.toContain("Outro PC");
  });

  it("marca a tela aberta; produto e adicionar produto contam como Produtos, voo como Voos", () => {
    expect(nav("#/p/3")).toMatch(/href="#\/" aria-current="page"/);
    expect(nav("#/add")).toMatch(/href="#\/" aria-current="page"/);
    expect(nav("#/add/voo")).toMatch(/href="#\/voos" aria-current="page"/);
    expect(nav("#/v/4")).toMatch(/href="#\/voos" aria-current="page"/);
    expect(nav("#/lojas")).toMatch(/href="#\/lojas" aria-current="page"/);
    expect(nav("#/lixeira")).toMatch(/href="#\/lixeira" aria-current="page"/);
  });
});

const flight = {
  id: 4,
  title: "São Paulo ⇄ Lisboa",
  status: "monitoring",
  outbound: "2027-03-12",
  return_date: "2027-03-26",
  people: "2 adultos",
  nonstop: true,
  route: "GRU, CGH → LIS",
  price: "8550.00",
  summary: "TAP · direto",
  deviation: "-5.0",
  reference: "9000.00",
  typical: ["7900", "9600"],
  threshold: "10",
  alert_price: "8100.00",
  level: "low",
  checked_at: 1_800_000_000 - 3600,
  error: null,
  url: "https://www.google.com/travel/flights?tfs=X",
  options: [
    { airline: "TAP", numbers: "TP 82", departure: "21:55", arrival: "11:30", route: "GRU → LIS",
      duration: "10 h 35 min", stops: 0, price: "8550", deviation: "-5.0" },
    { airline: "<Azul>", numbers: "AD 1", departure: "08:00", arrival: "23:00", route: "VCP → LIS",
      duration: "15 h", stops: 1, price: "9100", deviation: "1.1" },
  ],
  history: [
    { d: "2026-12-01", avg: "9000.00", best: "8800" },
    { d: "2026-12-02", avg: "8900.00", best: "8550" },
  ],
};

describe("voos", () => {
  it("cada voo no cartão do PC: rota, datas, pessoas, menor preço, valor médio e alerta", () => {
    const html = flightsScreen({ products: [], flights: [flight] });
    expect(html).toContain("São Paulo ⇄ Lisboa");
    expect(html).toContain('href="#/v/4"');
    expect(html).toContain("12/03/2027 a 26/03/2027");
    expect(html).toContain("2 adultos");
    expect(html).toContain("só direto");
    expect(html).toMatch(/Menor preço.*R\$\s8\.550,00/s);
    expect(html).toContain("TAP · direto");
    expect(html).toContain("dev-below");
    expect(html).toMatch(/alerta em R\$\s8\.100,00/);
  });

  it("separa monitorando, sem monitorar e encerrados, como no PC", () => {
    const html = flightsScreen({
      flights: [flight, { ...flight, id: 5, status: "paused" }, { ...flight, id: 6, status: "ended" }],
    });
    expect(html.indexOf("Monitorando")).toBeLessThan(html.indexOf("Sem monitorar"));
    expect(html.indexOf("Sem monitorar")).toBeLessThan(html.indexOf("Encerrados"));
    expect(html).toContain("Pausado");
    expect(html).toContain("Encerrado: a data da ida passou");
  });

  it("tem o botão de adicionar voo e avisa quando não tem nenhum", () => {
    const html = flightsScreen({ flights: [] });
    expect(html).toContain('href="#/add/voo"');
    expect(html).toContain("Nenhum voo sendo monitorado");
  });

  it("PC antigo, que não manda voos: diz para atualizar o PC", () => {
    expect(flightsScreen({ products: [] })).toContain("Atualize o Price Monitor no PC");
  });

  it("ainda sem lista do PC: não mostra nada além do título", () => {
    expect(flightsScreen(null)).not.toContain("Atualize");
  });

  it("voo sem preço mostra o erro da checagem", () => {
    const html = flightsScreen({ flights: [{ ...flight, price: null, summary: null, error: "Nenhum voo com preço." }] });
    expect(html).toContain("Nenhum voo com preço.");
  });
});

describe("página do voo", () => {
  it("tem os números do PC, as opções de hoje, o link do Google Voos e o gráfico", () => {
    const html = flightScreen(flight, 1_800_000_000);
    expect(html).toContain('href="#/voos"');
    expect(html).toContain("Ida 12/03/2027 · volta 26/03/2027");
    expect(html).toContain("GRU, CGH → LIS");
    expect(html).toMatch(/R\$\s7\.900,00–R\$\s9\.600,00/);
    expect(html).toMatch(/Alerta.*R\$\s8\.100,00/s);
    expect(html).toContain("10,0% abaixo do valor médio");
    expect(html).toContain("Preço baixo");
    expect(html).toContain("TP 82");
    expect(html).toContain("21:55 → 11:30");
    expect(html).toContain("1 parada");
    expect(html).toContain("&lt;Azul&gt;");
    expect(html).toContain('href="https://www.google.com/travel/flights?tfs=X"');
    expect(html).toContain("data-chart");
    expect(html).toContain("Menor preço do dia");
    expect(html).toContain("Um ponto por dia, preço total da viagem.");
    expect(html).not.toContain("mais barata hoje");
    expect(html).not.toContain("parcelado");
  });

  it("loja lida direto no site dela abre a busca de lá; as outras não têm link", () => {
    const url = "https://www.maxmilhas.com.br/busca-passagens-aereas/RT/GRU/LIS/2027-03-12/2027-03-26/2/0/0/EC";
    const sellers = [
      { name: "MaxMilhas", price: "8100", airline: false, separate: false, url },
      { name: "TAP", price: "8550", airline: true, separate: false },
      { name: "Falsa", price: "8600", airline: false, separate: false, url: "javascript:alert(1)" },
    ];
    const html = flightScreen({ ...flight, options: [{ ...flight.options[0], sellers }] }, 1_800_000_000);
    expect(html).toContain(`<a href="${url}" target="_blank" rel="noopener noreferrer">MaxMilhas ↗</a>`);
    expect(html).not.toContain("javascript:");
    expect(html).toContain("<strong>TAP</strong>");
  });

  it("com as lojas da checagem, mostra Lojas de hoje no lugar de Voos de hoje, como no PC", () => {
    const sellers = [
      { name: "maxmilhas", price: "8200", airline: false, separate: false, deviation: "-8.9" },
      { name: "<Gotogate>", price: "8300", airline: false, separate: true, deviation: "-7.8" },
      { name: "TAP", price: "8550", airline: true, separate: false, deviation: "-5.0" },
    ];
    const withStores = {
      ...flight,
      options: [{ ...flight.options[0], sellers, returning: { numbers: "TP 83", departure: "13:00", arrival: "20:10", route: "LIS → GRU" } }],
      chart_stores: ["maxmilhas", "TAP"],
      history: [
        { d: "2026-12-01", avg: "9000.00", best: "8800", s: ["8800", "9000"] },
        { d: "2026-12-02", avg: "8900.00", best: "8200", s: ["8200", "8550"] },
      ],
    };
    const html = flightScreen(withStores, 1_800_000_000);
    expect(html).toContain("Lojas de hoje");
    expect(html).toContain("Lojas do Google Voos e da MaxMilhas");
    expect(html).not.toContain("Voos de hoje");
    expect(html).toContain("<th>Loja</th><th>Companhia</th>");
    expect(html.match(/data-label="Companhia">TAP</g)).toHaveLength(3);
    expect(html.indexOf("maxmilhas")).toBeLessThan(html.indexOf("&lt;Gotogate&gt;"));
    expect(html).toContain("companhia aérea");
    expect(html).toContain("ida e volta separadas");
    expect(html).toMatch(/R\$\s8\.200,00/);
    expect(html).toContain("Volta 13:00 → 20:10");
    expect(html).toContain("TP 83");
    expect(html).not.toContain("AD 1");
    expect(html).toContain("Por loja");
    expect(flightScreen(withStores, 1_800_000_000, "all", "stores")).toContain("line line-s2");
  });

  it("checagem sem lojas mostra cada voo em Lojas de hoje vendido pela companhia, sem Por loja", () => {
    const html = flightScreen(flight, 1_800_000_000);
    expect(html).toContain("Lojas de hoje");
    expect(html).not.toContain("Voos de hoje");
    expect(html).toContain("<th>Loja</th><th>Companhia</th>");
    expect(html).toContain('<td class="cell-head"><strong>TAP</strong></td>');
    expect(html).not.toContain("Por loja");
  });

  it("histórico com o menor e o maior preço já vistos e o que o Google diz hoje, como no PC", () => {
    const html = flightScreen(flight, 1_800_000_000);
    expect(html).toMatch(/Menor preço já visto.*R\$\s8\.550,00.*02\/12\/2026/s);
    expect(html).toMatch(/Maior preço já visto.*R\$\s8\.800,00.*01\/12\/2026/s);
    expect(html).toMatch(/Google diz hoje.*Preço baixo/s);
  });

  it("só ida diz só ida; sem opções diz que ainda não checou", () => {
    const html = flightScreen({ ...flight, return_date: null, options: [], history: [] });
    expect(html).toContain("só ida");
    expect(html).toContain("Ainda sem preço");
  });

  it("link do Google que não é http(s) não vira link", () => {
    expect(flightScreen({ ...flight, url: "javascript:alert(1)" })).not.toContain("javascript:");
  });

  it("voo que sumiu do PC", () => {
    expect(flightScreen(undefined)).toContain("Voo não encontrado");
  });
});

describe("lojas", () => {
  const stores = [
    { id: 1, name: "Amazon", domain: "amazon.com.br", enabled: true },
    { id: 2, name: "<Kabum>", domain: "kabum.com.br", enabled: false },
  ];

  it("bloqueadas primeiro, depois liberadas, com nome e site, como no PC", () => {
    const html = storesScreen({ stores });
    expect(html.indexOf("Bloqueadas")).toBeLessThan(html.indexOf("Liberadas"));
    expect(html.indexOf("&lt;Kabum&gt;")).toBeLessThan(html.indexOf("Liberadas"));
    expect(html.indexOf("Amazon")).toBeGreaterThan(html.indexOf("Liberadas"));
    expect(html).toContain("amazon.com.br");
    expect(html).toContain("store-blocked");
  });

  it("cor de cada loja como no PC, sem estilo inline (a página só aceita o CSS dos arquivos)", () => {
    const html = storesScreen({ stores });
    expect(html).toContain('data-hue="94"');
    expect(html).not.toContain("style=");
  });

  it("sem loja bloqueada, diz isso", () => {
    expect(storesScreen({ stores: [stores[0]] })).toContain("Nenhuma loja bloqueada.");
  });

  it("PC antigo, que não manda lojas: diz para atualizar o PC", () => {
    expect(storesScreen({ products: [] })).toContain("Atualize o Price Monitor no PC");
  });
});

describe("lixeira", () => {
  const now = 1_800_000_000;
  const trash = {
    days: 30,
    products: [{ id: 1, title: "Fone <velho>", image: "https://img/f.jpg", trashed_at: now - 3 * 86400 }],
    flights: [{ id: 2, title: "Rio → Salvador", trashed_at: now - 29.5 * 86400 }],
  };

  it("produtos e voos, com quantos dias faltam para apagar de vez", () => {
    const html = trashScreen({ trash }, now);
    expect(html).toContain("Fone &lt;velho&gt;");
    expect(html).toContain("27 dias");
    expect(html).toContain("Rio → Salvador");
    expect(html).toContain("1 dia");
    expect(html).toContain("thumb-plane");
    expect(html).toContain("apagados de vez depois de 30 dias");
  });

  it("vazia diz que está vazia", () => {
    expect(trashScreen({ trash: { days: 30, products: [], flights: [] } }, now)).toContain("A lixeira está vazia.");
  });

  it("PC antigo, que não manda a lixeira: diz para atualizar o PC", () => {
    expect(trashScreen({ products: [] }, now)).toContain("Atualize o Price Monitor no PC");
  });
});

describe("adicionar voo", () => {
  it("tem os campos da aba Voos do PC: ida e volta, origem, destino, datas, pessoas e só direto", () => {
    const html = addScreen({ kind: "flight" });
    for (const name of ["origin", "destination", "outbound", "return_date", "adults", "children", "infants", "nonstop"]) {
      expect(html).toContain(`name="${name}"`);
    }
    expect(html).toContain("Ida e volta");
    expect(html).toContain("Monitorar voo");
    expect(html).toMatch(/desligado.*guardado/s);
  });

  it("Produto e Voo lado a lado, com o escolhido marcado", () => {
    expect(addScreen({ kind: "flight" })).toMatch(/href="#\/add\/voo" aria-selected="true"/);
    expect(addScreen({})).toMatch(/href="#\/add" aria-selected="true"/);
  });

  it("corrigir um voo recusado traz o que tinha sido digitado e o motivo", () => {
    const flight = { origin: "Lugar <x>", destination: "LIS", outbound: "2027-03-12", return_date: null, adults: 2, children: 1, infants: 0, nonstop: true };
    const html = addScreen({ kind: "flight", flight, error: "Não achei o aeroporto de origem." });
    expect(html).toContain('value="Lugar &lt;x&gt;"');
    expect(html).toMatch(/value="oneway" checked/);
    expect(html).toMatch(/name="nonstop" value="true" checked/);
    expect(html).toContain("2 adultos, 1 criança");
    expect(html).toContain("Não achei o aeroporto de origem.");
  });

  it("texto das pessoas como no PC", () => {
    expect(paxText({})).toBe("1 adulto");
    expect(paxText({ adults: 2, children: 0, infants: 1 })).toBe("2 adultos, 1 bebê");
  });

  it("voo esperando o PC aparece com o avião, a rota e as datas", () => {
    const item = { req: "v1", kind: "flight", origin: "GRU", destination: "Lisboa", outbound: "2027-03-12", return_date: "2027-03-26", at: 1_800_000_000 };
    const html = listScreen(null, { queue: [item] });
    expect(html).toContain("Voo GRU ⇄ Lisboa");
    expect(html).toContain("12/03/2027 a 26/03/2027");
    expect(html).toContain("thumb-plane");
  });
});

describe("pareamento", () => {
  it("no iPhone fora da tela inicial, explica como instalar antes", () => {
    expect(pairingScreen({ ios: true, standalone: false })).toContain("Adicionar à Tela de Início");
    expect(pairingScreen({ ios: true, standalone: true })).not.toContain("Adicionar à Tela de Início");
    expect(pairingScreen({ ios: false, standalone: false })).toContain("Ler QR code");
  });

  it("manda adicionar o aparelho em Aparelhos, no PC", () => {
    const screen = pairingScreen({ ios: false, standalone: false });
    expect(screen).toContain("<b>Aparelhos</b>");
    expect(screen).toContain("<b>Adicionar aparelho</b>");
    expect(screen).not.toContain("<b>Celular</b>");
  });

  it("QR code lido pelo Safari do iPhone avisa que o código continua valendo", () => {
    const screen = pairingScreen({ ios: true, standalone: false, linkWaiting: true });
    expect(screen).toContain("Adicionar à Tela de Início");
    expect(screen).toContain("continua valendo");
    expect(pairingScreen({ ios: true, standalone: false })).not.toContain("continua valendo");
  });

  it("mostra a versão do app do celular e a do PC", () => {
    const screen = settingsScreen({ pairedAt: null, alerts: true, version: "0.4.6", pcVersion: "0.4.6" });
    expect(screen).toMatch(/Versão deste app.*0\.4\.6/s);
    expect(screen).toMatch(/Versão do PC.*0\.4\.6/s);
    expect(settingsScreen({ pairedAt: null, alerts: true, version: "0.4.6" })).toMatch(/Versão do PC.*antiga/s);
  });

  it("configurações mandam remover o celular em Aparelhos", () => {
    const screen = settingsScreen({ pairedAt: null, alerts: false, version: "1" });
    expect(screen).toContain("<b>Aparelhos</b>");
    expect(screen).not.toContain("<b>Celular</b>");
  });
});

describe("escape", () => {
  it("escapa HTML", () => {
    expect(esc(`<a href="x">'&`)).toBe("&lt;a href=&quot;x&quot;&gt;&#39;&amp;");
  });
});

describe("ações nas telas", () => {
  const acts = (html) => [...html.matchAll(/data-act="([^"]+)"/g)].map((m) => m[1]);

  it("produto monitorado: pausar, comprei, gatilho do alerta e lixeira", () => {
    const html = productScreen(product);
    expect(acts(html)).toEqual(["pause", "purchased", "threshold", "trash"]);
    expect(html).toContain('data-target="product" data-id="3"');
    expect(html).toContain('role="switch" aria-checked="true"');
    expect(html).toMatch(/id="pct"[^>]*value="5"/);
  });

  it("produto pausado volta a monitorar pelo mesmo botão", () => {
    const html = productScreen({ ...product, status: "paused" });
    expect(acts(html)[0]).toBe("monitor");
    expect(html).toContain('aria-checked="false"');
  });

  it("produto comprado só pode voltar a ser monitorado", () => {
    expect(acts(productScreen({ ...product, status: "purchased" }))).toEqual(["monitor", "threshold", "trash"]);
  });

  it("mudança guardada para o PC aparece marcada", () => {
    expect(productScreen({ ...product, pending: true })).toContain("Aguardando o PC");
    expect(productScreen(product)).not.toContain("Aguardando o PC");
  });

  it("voo: as mesmas ações; encerrado só tem alerta e lixeira", () => {
    expect(acts(flightScreen(flight))).toEqual(["pause", "purchased", "threshold", "trash"]);
    expect(flightScreen(flight)).toContain('data-target="flight" data-id="4"');
    expect(acts(flightScreen({ ...flight, status: "ended" }))).toEqual(["threshold", "trash"]);
    expect(flightScreen({ ...flight, pending: true })).toContain("Aguardando o PC");
  });

  it("lixeira tem o restaurar de cada item, sem apagar de vez", () => {
    const html = trashScreen({ trash: { days: 30, products: [{ id: 1, title: "A", trashed_at: 0 }], flights: [{ id: 2, title: "B", trashed_at: 0 }] } }, 0);
    expect(acts(html)).toEqual(["restore", "restore"]);
    expect(html).toContain('data-target="flight" data-id="2"');
    expect(html).not.toContain("Apagar");
  });

  it("loja liberada pode ser bloqueada e a bloqueada, desbloqueada", () => {
    const html = storesScreen({ stores: [{ id: 1, name: "A", domain: "a", enabled: true }, { id: 2, name: "B", domain: "b", enabled: false, pending: true }] });
    expect(acts(html)).toEqual(["unblock", "block"]);
    expect(html).toContain("Aguardando o PC");
  });

  it("ação esperando o PC aparece na fila sem o Corrigir; a que ele já fez, não aparece", () => {
    const queue = [
      { req: "a", kind: "action", target: "product", id: 3, do: "pause", title: "Cooktop", at: 1 },
      { req: "b", kind: "action", target: "product", id: 4, do: "trash", title: "Fone", at: 1, error: "Sem vaga" },
      { req: "c", kind: "action", target: "store", id: 1, do: "block", title: "Kabum", at: 1, done: true },
    ];
    const html = listScreen({ products: [] }, { queue });
    expect(html).toContain("Pausar: Cooktop");
    expect(html).toContain("Sem vaga");
    expect(html).not.toContain("data-edit");
    expect(html).not.toContain("Kabum");
  });
});
