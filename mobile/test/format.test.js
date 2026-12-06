import { describe, expect, it } from "vitest";
import { ago, money, pct } from "../src/format.js";

describe("formatos", () => {
  it("dinheiro em reais", () => {
    expect(money("3299.00").replace(/\s/g, " ")).toBe("R$ 3.299,00");
    expect(money(null)).toBe("—");
  });

  it("desvio do valor médio com sinal", () => {
    expect(pct("-5.0")).toBe("−5%");
    expect(pct("12.4")).toBe("+12%");
    expect(pct("0.4")).toBe("0%");
    expect(pct(null)).toBe("");
  });

  it("tempo relativo", () => {
    const now = 1_800_000_000;
    expect(ago(now - 30, now)).toBe("agora há pouco");
    expect(ago(now - 600, now)).toBe("há 10 min");
    expect(ago(now - 7200, now)).toBe("há 2 h");
    expect(ago(now - 3 * 86400, now)).toBe("há 3 dias");
  });
});
