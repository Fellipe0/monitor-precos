import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { chartData, chartSvg, PERIODS, sinceDay } from "../src/chart.js";

// O que o PC desenha para os mesmos históricos (gerado por tests/test_mobile_chart.py).
const cases = JSON.parse(readFileSync(new URL("../../tests/fixtures/mobile/chart.json", import.meta.url), "utf-8"));

describe("gráfico igual ao do PC", () => {
  for (const [name, { history, pc, stores }] of Object.entries(cases)) {
    it(`desenha ${name} como o PC`, () => {
      const c = chartData(history, "Kabum", stores);
      expect(c.series.map((s) => ({ key: s.key, name: s.name, path: s.path, end: s.end }))).toEqual(pc.series);
      expect(c.ticks).toEqual(pc.ticks);
      expect(c.x_labels).toEqual(pc.x_labels);
      expect([c.width, c.height, c.left, c.right, c.top, c.bottom]).toEqual(pc.box);
    });
  }

  it("sem dias, nada para desenhar", () => {
    expect(chartData([], "Kabum")).toBeNull();
    expect(chartSvg([], "Kabum")).toContain("Ainda não há histórico");
  });

  it("legenda e linhas com as mesmas cores e nomes do PC", () => {
    const html = chartSvg(cases.subida_e_queda.history, "Kabum");
    expect(html).toContain("line line-best");
    expect(html).toContain("line line-avg");
    expect(html).toContain("Kabum");
    expect(html).not.toContain("mais barata hoje"); // a linha é o menor preço do dia, como no PC
    expect(html).toContain("Valor médio");
    expect(html).toContain("Um ponto por dia, pagando parcelado.");
    expect(html).toContain("R$ 3.127,08");
    expect(html).toContain("01/11");
  });

  it('"Por loja": a média e uma linha por loja, cada dia com o preço de cada uma', () => {
    const { history, stores } = cases.por_loja;
    const html = chartSvg(history, "Menor preço do dia", undefined, stores);
    expect(html).toContain("line line-s1");
    expect(html).toContain("line line-s3");
    expect(html).not.toContain("line line-best");
    expect(html).toMatch(/Valor médio.*maxmilhas.*123Milhas.*Azul/s);
    const c = chartData(history, "x", stores);
    expect(c.points[1].rows.map((r) => r.value)).toEqual(["R$ 28.000,00", "R$ 22.100,00", "—", "R$ 48.100,00"]);
  });

  it("nome de loja vindo de página de terceiro é escapado", () => {
    expect(chartSvg(cases.um_dia.history, "<b>x</b>")).not.toContain("<b>x</b>");
  });

  it("cada dia vai junto para o toque mostrar a data e os dois valores", () => {
    const c = chartData(cases.subida_e_queda.history, "Kabum");
    expect(c.points[2]).toMatchObject({ date: "03/11/2026" });
    expect(c.points[2].rows.map((r) => r.value)).toEqual(["—", "R$ 3.571,20"]);
  });
});

describe("períodos como no PC", () => {
  it("7 dias, 30 dias e Tudo", () => {
    expect(PERIODS.map((p) => p.label)).toEqual(["7 dias", "30 dias", "Tudo"]);
  });

  it("7 dias conta hoje e os 6 anteriores", () => {
    expect(sinceDay("7", new Date("2026-12-08T12:00:00Z"))).toBe("2026-12-02");
    expect(sinceDay("all", new Date("2026-12-08T12:00:00Z"))).toBeNull();
  });
});
