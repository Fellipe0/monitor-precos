import { afterEach, describe, expect, it, vi } from "vitest";
import * as crypto from "../src/crypto.js";
import { KIND_SIGNAL, KIND_STORED, Store, Sync, linkOnOpen, mergeSnapshot, parsePairing, sharedLink } from "../src/sync.js";

class MemoryStorage {
  constructor() { this.items = new Map(); }
  getItem(k) { return this.items.has(k) ? this.items.get(k) : null; }
  setItem(k, v) { this.items.set(k, String(v)); }
  removeItem(k) { this.items.delete(k); }
}

// Relay de mentira: guarda o que foi publicado e entrega eventos aos inscritos.
function fakeRelay() {
  const sockets = [];
  const published = [];
  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      sockets.push(this);
      setTimeout(() => { this.readyState = 1; this.onopen?.(); }, 0);
    }
    send(raw) {
      const msg = JSON.parse(raw);
      if (msg[0] === "EVENT") published.push(msg[1]);
      if (msg[0] === "REQ") this.filters = msg.slice(2);
    }
    close() { this.readyState = 3; }
  }
  const deliver = (ev) => sockets.forEach((s) => s.onmessage?.({ data: JSON.stringify(["EVENT", "pm", ev]) }));
  return { FakeWebSocket, published, deliver, sockets };
}

const pcKey = crypto.newPrivateKey();
const secret = new Uint8Array(32).fill(7);

function pairing() {
  const blob = { v: 1, pc: crypto.publicKey(pcKey), k: crypto.b64url(secret), r: ["wss://r1"], vapid: "x" };
  const url = "https://app/#p=" + crypto.b64url(new TextEncoder().encode(JSON.stringify(blob)));
  return { ...parsePairing(url), me: crypto.newPrivateKey() };
}

async function fromPc(kind, tagPurpose, payload, key = pcKey) {
  const content = await crypto.encrypt(secret, payload);
  return crypto.signEvent(key, kind, [["d", await crypto.channelTag(secret, tagPurpose)]], content);
}

async function started() {
  const relay = fakeRelay();
  const store = new Store(new MemoryStorage());
  const onChange = vi.fn();
  const sync = new Sync({ pairing: pairing(), store, onChange, WebSocketImpl: relay.FakeWebSocket, RTCImpl: null });
  await sync.start();
  await new Promise((r) => setTimeout(r, 5));
  return { relay, store, sync, onChange };
}

const tick = () => new Promise((r) => setTimeout(r, 20));

// Teste que falha no meio não deixa o relógio falso para o próximo.
afterEach(() => vi.useRealTimers());

// Igual a started(), mas sem esperar com setTimeout (para os testes de relógio falso).
async function startedWith() {
  const relay = fakeRelay();
  const store = new Store(new MemoryStorage());
  const sync = new Sync({ pairing: pairing(), store, WebSocketImpl: relay.FakeWebSocket, RTCImpl: null });
  await sync.start();
  await vi.advanceTimersByTimeAsync(5);
  return { relay, store, sync };
}

describe("QR code de pareamento", () => {
  it("lê o link do PC", () => {
    const p = pairing();
    expect(p.pc).toBe(crypto.publicKey(pcKey));
    expect(p.r).toEqual(["wss://r1"]);
  });

  it("recusa o que não é do Price Monitor", () => {
    expect(parsePairing("https://outro.site/")).toBeNull();
    expect(parsePairing("https://x/#p=lixo")).toBeNull();
    expect(parsePairing(null)).toBeNull();
  });
});

describe("caixa postal", () => {
  it("lista enviada pelo PC fica salva no celular", async () => {
    const { relay, store, onChange } = await started();
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 10, products: [{ id: 1, title: "Cooktop" }] } }));
    await tick();
    expect(store.snapshot.products[0].title).toBe("Cooktop");
    expect(onChange).toHaveBeenCalled();
  });

  it("ignora quem não é o PC pareado e lista mais velha que a salva", async () => {
    const { relay, store } = await started();
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 50, products: [] } }));
    await tick();
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 99, products: [{ id: 9 }] } }, crypto.newPrivateKey()));
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 20, products: [{ id: 2 }] } }));
    await tick();
    expect(store.snapshot.generated_at).toBe(50);
  });

  it("sinal de vida guarda a última hora em que o PC estava ligado", async () => {
    const { relay, store } = await started();
    relay.deliver(await fromPc(KIND_STORED, "beat", { t: "beat", at: 1234 }));
    await tick();
    expect(store.lastBeat).toBe(1234);
  });

  it("lista recebida do PC também conta como sinal de vida", async () => {
    const { relay, store } = await started();
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 5000, products: [] } }));
    await tick();
    expect(store.lastBeat).toBe(5000);
  });

  it("ao voltar para o app, reabre os relays e pede de novo o último sinal de vida", async () => {
    const { relay, sync } = await started();
    const before = relay.sockets.length;
    sync.startedAt = 0;
    sync.reconnect();
    await tick();
    expect(relay.sockets.slice(0, before).every((s) => s.readyState === 3)).toBe(true);
    expect(relay.sockets.length).toBe(before * 2);
    expect(relay.sockets.at(-1).filters[0]["#d"]).toHaveLength(2); // lista e sinal de vida
    expect(sync.startedAt).toBeGreaterThan(0); // "procurando o PC" de novo por alguns segundos
  });

  it("lista enxugada mantém o histórico que já estava salvo", () => {
    const old = { generated_at: 1, products: [{ id: 1, history: [{ d: "2026-12-01" }] }] };
    const slim = { generated_at: 2, products: [{ id: 1, history: [] }, { id: 2, history: [] }] };
    const merged = mergeSnapshot(old, slim, true);
    expect(merged.products[0].history).toEqual([{ d: "2026-12-01" }]);
    expect(merged.products[1].history).toEqual([]);
  });
});

describe("olá para o PC", () => {
  it("vai cifrado com a chave do QR code e leva o nome e as notificações", async () => {
    const { relay, sync } = await started();
    await sync.hello("iPhone", { endpoint: "https://push/x" });
    const ev = relay.published.at(-1);
    expect(ev.kind).toBe(KIND_STORED);
    expect(ev.tags).toEqual([["d", await crypto.channelTag(secret, "hello")]]);
    expect(await crypto.decrypt(secret, ev.content)).toEqual({ t: "hello", name: "iPhone", push: { endpoint: "https://push/x" } });
  });
});

describe("adicionar produto pelo celular", () => {
  async function pcReply(sync, payload) {
    const content = await crypto.encrypt(secret, payload);
    return crypto.signEvent(pcKey, KIND_SIGNAL, [["p", crypto.publicKey(sync.pairing.me)]], content);
  }

  it("manda o link cifrado só para o PC e devolve a resposta dele", async () => {
    const { relay, sync } = await started();
    const pending = sync.addProduct("https://www.kabum.com.br/produto/1", "Cooktop");
    await tick();
    const ev = relay.published.at(-1);
    expect(ev.kind).toBe(KIND_SIGNAL);
    expect(ev.tags).toEqual([["p", crypto.publicKey(pcKey)]]);
    const sent = await crypto.decrypt(secret, ev.content);
    expect(sent).toMatchObject({ t: "add", url: "https://www.kabum.com.br/produto/1", title: "Cooktop" });
    relay.deliver(await pcReply(sync, { t: "added", req: "outro", ok: false, error: "não é este" }));
    relay.deliver(await pcReply(sync, { t: "added", req: sent.req, ok: true, id: 7, title: "Cooktop" }));
    expect(await pending).toMatchObject({ ok: true, id: 7, title: "Cooktop" });
  });

  it("PC que não responde: explica que ele precisa estar ligado", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout"] });
    try {
      const { sync } = await startedWith();
      const pending = sync.addProduct("https://www.kabum.com.br/produto/1");
      await vi.advanceTimersByTimeAsync(90_000); // o prazo conta desde o toque, mesmo com a cifra demorando
      const answer = await pending;
      expect(answer.ok).toBe(false);
      expect(answer.error).toMatch(/PC não respondeu/);
    } finally {
      vi.useRealTimers();
    }
  });

  it("sem conexão com nenhum servidor: diz isso na hora", async () => {
    const { sync } = await started();
    sync.relays.sockets.clear();
    const answer = await sync.addProduct("https://www.kabum.com.br/produto/1");
    expect(answer.ok).toBe(false);
    expect(answer.error).toMatch(/internet/);
  });

  it("Compartilhar no Android: acha o link no que o app da loja mandou", () => {
    expect(sharedLink("?url=https%3A%2F%2Fwww.kabum.com.br%2Fp%2F1")).toBe("https://www.kabum.com.br/p/1");
    expect(sharedLink("?text=Olha+esse+https%3A%2F%2Fmeli.la%2FabC1+barato")).toBe("https://meli.la/abC1");
    expect(sharedLink("?title=nada")).toBeNull();
    expect(sharedLink("")).toBeNull();
  });

  it("QR code lido pela câmera conecta na hora, menos no iPhone fora da tela inicial", () => {
    const hash = "#p=abc";
    expect(linkOnOpen({ hash, ios: false, standalone: false })).toBe("pair");
    expect(linkOnOpen({ hash, ios: true, standalone: true })).toBe("pair");
    // No Safari o código seria gasto e o app instalado não veria o pareamento.
    expect(linkOnOpen({ hash, ios: true, standalone: false })).toBe("install");
    expect(linkOnOpen({ hash: "#/", ios: true, standalone: false })).toBeNull();
    expect(linkOnOpen({ hash: "", ios: false, standalone: false })).toBeNull();
  });
});

describe("o que fica salvo", () => {
  it("esquecer apaga o pareamento e os dados", () => {
    const store = new Store(new MemoryStorage());
    store.pairing = { pc: "x" };
    store.snapshot = { products: [] };
    store.lastBeat = 5;
    store.forget();
    expect([store.pairing, store.snapshot, store.lastBeat]).toEqual([null, null, 0]);
  });
});
