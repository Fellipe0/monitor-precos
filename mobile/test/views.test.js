import { describe, expect, it } from "vitest";
import { addScreen, deviation, esc, listScreen, nav, pairingScreen, paxText, productScreen, settingsScreen } from "../src/views.js";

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
    const html = productScreen({ ...product, chart_store: "Kabum" }, 1_800_000_000);
    expect(html).toContain('data-period="7"');
    expect(html).toMatch(/class="period on" data-period="all"/);
    expect(html).toMatch(/Kabum.*mais barata hoje/s);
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
  it("tem o que existe no celular, sem Aparelhos nem Outro PC", () => {
    const html = nav("#/");
    expect(html).toContain("Produtos");
    expect(html).toContain("Adicionar");
    expect(html).not.toContain("Aparelhos");
    expect(html).not.toContain("Outro PC");
  });

  it("marca a tela aberta; a página do produto conta como Produtos", () => {
    expect(nav("#/p/3")).toMatch(/href="#\/" aria-current="page"/);
    expect(nav("#/add/voo")).toMatch(/href="#\/add" aria-current="page"/);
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
