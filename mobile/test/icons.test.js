import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (name) => readFileSync(new URL(`../public/${name}`, import.meta.url), "utf8");

describe("ícone que segue o tema", () => {
  it("a aba tem os dois ícones para o tema escolher", () => {
    expect(read("index.html")).toContain(
      '<link rel="icon" id="favicon" href="icon-192.png" data-light="icon-192.png" data-dark="icon-dark-192.png">',
    );
  });

  it("o tema é aplicado antes de desenhar a tela", () => {
    const html = read("index.html");
    expect(html.indexOf('<script src="theme.js"></script>')).toBeGreaterThan(-1);
    expect(html.indexOf('<script src="theme.js"></script>')).toBeLessThan(html.indexOf("</head>"));
  });

  it("o topo tem o letreiro em pixel art, numa linha ou em duas, nas duas cores", () => {
    const html = read("index.html");
    for (const name of ["line-light", "line-dark", "stack-light", "stack-dark"]) {
      expect(html).toContain(`src="wordmark-${name}.svg"`);
    }
  });

  it("o ícone escuro e o tema funcionam sem internet", () => {
    expect(read("sw.js")).toContain('"icon-dark-192.png"');
    expect(read("sw.js")).toContain('"theme.js"');
    expect(read("sw.js")).toContain('"wordmark-line-dark.svg"');
  });
});
