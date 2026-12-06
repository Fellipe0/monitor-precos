import { describe, expect, it } from "vitest";
import { chart, esc, listScreen, pairingScreen, productScreen } from "../src/views.js";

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
    { d: "2026-12-01", avg: "2000.00", low: "1950.00" },
    { d: "2026-12-02", avg: "1990.00", low: "1899.90" },
  ],
};

describe("lista", () => {
  it("mostra cada produto com o menor preço, a loja e o desvio", () => {
    const html = listScreen({ products: [product], last_check_at: 1_800_000_000 }, {});
    expect(html).toContain("Cooktop &lt;indução&gt;");
    expect(html).toMatch(/R\$\s1\.899,90/);
    expect(html).toContain("Kabum");
    expect(html).toContain("−5%");
    expect(html).toContain('href="#/p/3"');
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
    expect(html).toMatch(/Valor médio.*R\$\s2\.000,00/s);
    expect(html).toMatch(/Faixa do Google.*R\$\s1\.800,00 a R\$\s2\.200,00/s);
    expect(html).toMatch(/Alerta abaixo de.*R\$\s1\.900,00/s);
    expect(html).toContain("verificado há 10 min");
    expect(html).toContain("<svg");
  });

  it("link que não é http(s) não vira botão", () => {
    expect(productScreen(product)).not.toContain("javascript:");
  });

  it("produto que sumiu do PC", () => {
    expect(productScreen(undefined)).toContain("não encontrado");
  });
});

describe("pareamento", () => {
  it("no iPhone fora da tela inicial, explica como instalar antes", () => {
    expect(pairingScreen({ ios: true, standalone: false })).toContain("Adicionar à Tela de Início");
    expect(pairingScreen({ ios: true, standalone: true })).not.toContain("Adicionar à Tela de Início");
    expect(pairingScreen({ ios: false, standalone: false })).toContain("Ler QR code");
  });
});

describe("gráfico e escape", () => {
  it("precisa de 2 dias ou mais", () => {
    expect(chart([{ d: "x", avg: "1", low: "1" }])).not.toContain("<svg");
  });

  it("escapa HTML", () => {
    expect(esc(`<a href="x">'&`)).toBe("&lt;a href=&quot;x&quot;&gt;&#39;&amp;");
  });
});
