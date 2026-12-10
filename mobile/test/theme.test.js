// @vitest-environment jsdom
// Tema do app (Sistema / Claro / Escuro): o mesmo app/web/static/theme.js no PC e no celular.
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const system = { matches: false, listeners: [] };

function flipSystem(dark) {
  system.matches = dark;
  system.listeners.forEach((fn) => fn());
}

beforeAll(async () => {
  globalThis.matchMedia = () => ({
    get matches() { return system.matches; },
    addEventListener: (_, fn) => system.listeners.push(fn),
  });
  await import("../../app/web/static/theme.js");
});

beforeEach(() => {
  localStorage.clear();
  flipSystem(false);
  delete window.pywebview;
  document.head.innerHTML = '<link rel="icon" id="favicon" href="claro.png" data-light="claro.png" data-dark="escuro.png">';
  document.body.innerHTML = `
    <button data-theme-option="system">Sistema</button>
    <button data-theme-option="light">Claro</button>
    <button data-theme-option="dark">Escuro</button>`;
  PMTheme.apply();
});

const theme = () => document.documentElement.dataset.theme;
const pressed = () => [...document.querySelectorAll("[data-theme-option]")]
  .filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => b.dataset.themeOption);

describe("tema", () => {
  it("começa seguindo o sistema", () => {
    expect(PMTheme.choice()).toBe("system");
    expect(theme()).toBe("light");
    flipSystem(true);
    expect(theme()).toBe("dark");
    expect(pressed()).toEqual(["system"]);
  });

  it("escolher escuro vale mesmo com o sistema claro, e fica guardado", () => {
    document.querySelector('[data-theme-option="dark"]').click();
    expect(theme()).toBe("dark");
    expect(localStorage.getItem("pm-tema")).toBe("dark");
    expect(pressed()).toEqual(["dark"]);
    flipSystem(false);
    expect(theme()).toBe("dark");
  });

  it("escolher claro ignora o sistema escuro", () => {
    flipSystem(true);
    PMTheme.choose("light");
    expect(theme()).toBe("light");
  });

  it("a aba troca para o ícone do tema", () => {
    PMTheme.choose("dark");
    expect(document.getElementById("favicon").getAttribute("href")).toBe("escuro.png");
    PMTheme.choose("light");
    expect(document.getElementById("favicon").getAttribute("href")).toBe("claro.png");
  });

  it("avisa a janela do PC para trocar o ícone da barra de tarefas", () => {
    const sent = vi.fn();
    window.pywebview = { api: { theme: sent } };
    PMTheme.choose("dark");
    PMTheme.choose("system");
    expect(sent.mock.calls).toEqual([[true], [false]]);
  });

  it("um valor guardado estranho volta para o sistema", () => {
    localStorage.setItem("pm-tema", "roxo");
    expect(PMTheme.choice()).toBe("system");
  });
});
