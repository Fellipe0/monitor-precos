import { describe, expect, it } from "vitest";
import { ONLINE_WINDOW, status } from "../src/status.js";

const NOW = 1_800_000_000; // segundos
const snap = { generated_at: NOW - 600, last_check_at: NOW - 3600, products: [] };

describe("faixa de status", () => {
  it("conexão direta aberta: PC conectado", () => {
    const s = status({ direct: true, snapshot: snap, lastBeat: 0, online: true }, NOW);
    expect(s.tone).toBe("ok");
    expect(s.text).toMatch(/PC conectado/);
  });

  it("sinal de vida recente: PC ligado, mesmo sem conexão direta", () => {
    const s = status({ direct: false, snapshot: snap, lastBeat: NOW - 120, online: true }, NOW);
    expect(s.tone).toBe("ok");
    expect(s.text).toMatch(/PC conectado/);
  });

  it("sem sinal de vida há tempo: avisa que os preços não estão sendo atualizados", () => {
    const lastBeat = NOW - ONLINE_WINDOW - 60;
    const s = status({ direct: false, snapshot: snap, lastBeat, online: true, startedAt: NOW - 60 }, NOW);
    expect(s.tone).toBe("warn");
    expect(s.text).toMatch(/PC desligado ou app fechado desde/);
    expect(s.text).toMatch(/não estão sendo atualizados/);
    expect(s.text).toMatch(/última sincronização/);
  });

  it("logo depois de abrir ou voltar ao app: procura o PC antes de dizer que está desligado", () => {
    const lastBeat = NOW - ONLINE_WINDOW - 600; // o celular ficou um tempo sem receber nada
    const s = status({ direct: false, snapshot: snap, lastBeat, online: true, startedAt: NOW - 5 }, NOW);
    expect(s.tone).toBe("off");
    expect(s.text).toMatch(/Procurando o PC/);
    expect(s.text).not.toMatch(/desligado/);
  });

  it("sem internet no celular: diz isso, com a data dos dados salvos", () => {
    const s = status({ direct: false, snapshot: snap, lastBeat: NOW, online: false }, NOW);
    expect(s.tone).toBe("off");
    expect(s.text).toMatch(/Sem internet/);
  });

  it("nada recebido ainda: conectando, e depois de um tempo explica o que fazer", () => {
    const start = { direct: false, snapshot: null, lastBeat: 0, online: true, startedAt: NOW - 5 };
    expect(status(start, NOW).text).toMatch(/Conectando/);
    const late = { ...start, startedAt: NOW - 60 };
    expect(status(late, NOW).text).toMatch(/Price Monitor aberto/);
  });
});
