import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (name) => readFileSync(new URL(`../public/${name}`, import.meta.url), "utf8");

describe("ícone que segue o tema", () => {
  it("a aba usa o ícone azul no claro e o preto com verde no escuro", () => {
    const html = read("index.html");
    expect(html).toContain('<link rel="icon" href="icon-192.png" media="(prefers-color-scheme: light)">');
    expect(html).toContain('<link rel="icon" href="icon-dark-192.png" media="(prefers-color-scheme: dark)">');
  });

  it("o logo do topo troca com o tema", () => {
    expect(read("index.html")).toContain('<source srcset="icon-dark-192.png" media="(prefers-color-scheme: dark)">');
  });

  it("o ícone escuro funciona sem internet", () => {
    expect(read("sw.js")).toContain('"icon-dark-192.png"');
  });
});
