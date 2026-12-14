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
    expect(relay.sockets.at(-1).filters[0]["#d"]).toHaveLength(3); // lista, sinal de vida e respostas
    expect(sync.startedAt).toBeGreaterThan(0); // "procurando o PC" de novo por alguns segundos
  });

  it("lista enxugada mantém o histórico que já estava salvo", () => {
    const old = { generated_at: 1, products: [{ id: 1, history: [{ d: "2026-12-01" }] }] };
    const slim = { generated_at: 2, products: [{ id: 1, history: [] }, { id: 2, history: [] }] };
    const merged = mergeSnapshot(old, slim, true);
    expect(merged.products[0].history).toEqual([{ d: "2026-12-01" }]);
    expect(merged.products[1].history).toEqual([]);
  });

  it("lista enxugada mantém o histórico dos voos que já estava salvo", () => {
    const old = { generated_at: 1, products: [], flights: [{ id: 7, history: [{ d: "2026-12-01" }] }] };
    const slim = { generated_at: 2, products: [], flights: [{ id: 7, history: [] }, { id: 8, history: [] }] };
    const merged = mergeSnapshot(old, slim, true);
    expect(merged.flights[0].history).toEqual([{ d: "2026-12-01" }]);
    expect(merged.flights[1].history).toEqual([]);
  });

  it("lista enxugada de um PC antigo, sem voos, continua funcionando", () => {
    const merged = mergeSnapshot({ products: [] }, { products: [] }, true);
    expect(merged.flights).toBeUndefined();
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

  it("PC que não responde a tempo: o produto fica guardado no celular", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout"] });
    try {
      const { sync, store } = await startedWith();
      const pending = sync.addProduct("https://www.kabum.com.br/produto/1");
      await vi.advanceTimersByTimeAsync(90_000); // o prazo conta desde o toque, mesmo com a cifra demorando
      const answer = await pending;
      expect(answer.queued).toBe(true);
      expect(store.queue.map((i) => i.url)).toEqual(["https://www.kabum.com.br/produto/1"]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("sem conexão com nenhum servidor: guarda na hora, sem esperar", async () => {
    const { sync, store } = await started();
    sync.relays.sockets.clear();
    const answer = await sync.addProduct("https://www.kabum.com.br/produto/1");
    expect(answer.queued).toBe(true);
    expect(store.queue).toHaveLength(1);
  });

  it("PC desligado: não espera resposta e guarda", async () => {
    const { sync, store } = await started();
    const answer = await sync.addProduct("https://www.kabum.com.br/produto/1", null, { waitMs: 0 });
    expect(answer.queued).toBe(true);
    expect(store.queue).toHaveLength(1);
  });

  it("o mesmo link guardado de novo avisa que já está esperando", async () => {
    const { sync, store } = await started();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    const answer = await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    expect(answer.duplicate).toBe(true);
    expect(store.queue).toHaveLength(1);
  });

  it("resposta do PC tira o produto da fila", async () => {
    const { relay, sync, store } = await started();
    const pending = sync.addProduct("https://loja.com/a");
    await tick();
    const { req } = await crypto.decrypt(secret, relay.published.filter((e) => e.kind === KIND_SIGNAL).at(-1).content);
    relay.deliver(await pcReply(sync, { t: "added", req, ok: true, id: 7, title: "Cooktop" }));
    await pending;
    expect(store.queue).toEqual([]);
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

describe("fila do que foi cadastrado com o PC desligado", () => {
  async function queueEvents(relay) {
    const tag = await crypto.channelTag(secret, "queue");
    return relay.published.filter((e) => e.kind === KIND_STORED && e.tags[0][1] === tag);
  }

  it("vai cifrada para a caixa postal dos relays, que o PC lê quando ligar", async () => {
    const { relay, sync } = await started();
    await sync.addProduct("https://loja.com/a", "Cooktop", { waitMs: 0 });
    const ev = (await queueEvents(relay)).at(-1);
    const sent = await crypto.decrypt(secret, ev.content);
    expect(sent.t).toBe("queue");
    expect(sent.items).toEqual([expect.objectContaining({ kind: "product", url: "https://loja.com/a", title: "Cooktop" })]);
    expect(sent.items[0].at).toBeUndefined(); // só o que o PC precisa
  });

  it("é publicada de novo a cada conexão com os relays", async () => {
    const { relay, sync } = await started();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    const before = (await queueEvents(relay)).length;
    sync.reconnect();
    await tick();
    expect((await queueEvents(relay)).length).toBeGreaterThan(before);
  });

  it("recusada pelo PC fica fora do que é mandado", async () => {
    const { relay, sync, store } = await started();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    const [item] = store.queue;
    relay.deliver(await fromPc(KIND_STORED, "done", { t: "done", results: [{ req: item.req, ok: false, error: "Link inválido" }] }));
    await tick();
    expect(store.queue[0].error).toBe("Link inválido");
    const sent = await crypto.decrypt(secret, (await queueEvents(relay)).at(-1).content);
    expect(sent.items).toEqual([]);
  });

  it("respostas que o PC deixou com o celular fechado limpam a fila e avisam", async () => {
    const relay = fakeRelay();
    const store = new Store(new MemoryStorage());
    const settled = vi.fn();
    const sync = new Sync({ pairing: pairing(), store, onSettled: settled, WebSocketImpl: relay.FakeWebSocket, RTCImpl: null });
    await sync.start();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    const [item] = store.queue;
    expect(relay.sockets[0].filters[0]["#d"]).toContain(await crypto.channelTag(secret, "done"));
    relay.deliver(await fromPc(KIND_STORED, "done", { t: "done", results: [{ req: item.req, ok: true, title: "Cooktop" }, { req: "velho", ok: true }] }));
    await tick();
    expect(store.queue).toEqual([]);
    expect(settled).toHaveBeenCalledWith(expect.objectContaining({ req: item.req }), expect.objectContaining({ ok: true, title: "Cooktop" }));
    expect(settled).toHaveBeenCalledTimes(1);
  });

  it("sinal de vida do PC reenvia direto o que está esperando, no máximo a cada 5 minutos", async () => {
    const relay = fakeRelay();
    const store = new Store(new MemoryStorage());
    let now = 1000;
    const sync = new Sync({ pairing: pairing(), store, WebSocketImpl: relay.FakeWebSocket, RTCImpl: null, now: () => now });
    await sync.start();
    await tick();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 }); // já vai direto uma vez
    const [item] = store.queue;
    const adds = async () => {
      const out = [];
      for (const e of relay.published.filter((e) => e.kind === KIND_SIGNAL)) {
        const m = await crypto.decrypt(secret, e.content);
        if (m.t === "add") out.push(m);
      }
      return out;
    };
    const beat = async (at) => {
      relay.deliver(await fromPc(KIND_STORED, "beat", { t: "beat", at }));
      await tick();
    };
    await beat(1001);
    expect(await adds()).toHaveLength(1);
    now += 301;
    await beat(1302);
    await beat(1303);
    const sent = await adds();
    expect(sent).toHaveLength(2);
    expect(sent.at(-1)).toMatchObject({ req: item.req, url: "https://loja.com/a" });
  });

  it("voo vai para a fila e direto para o PC, com a rota, as datas e as pessoas", async () => {
    const { relay, sync, store } = await started();
    const flight = { origin: "GRU", destination: "Lisboa", outbound: "2027-03-12", return_date: null, adults: 2, children: 0, infants: 0, nonstop: true };
    const answer = await sync.addFlight(flight, { waitMs: 0 });
    expect(answer.queued).toBe(true);
    expect(store.queue[0]).toMatchObject({ kind: "flight", ...flight });
    const queued = await crypto.decrypt(secret, (await queueEvents(relay)).at(-1).content);
    expect(queued.items[0]).toMatchObject({ kind: "flight", origin: "GRU", adults: 2 });
    const direct = await crypto.decrypt(secret, relay.published.filter((e) => e.kind === KIND_SIGNAL).at(-1).content);
    expect(direct).toMatchObject({ t: "add", kind: "flight", req: store.queue[0].req, destination: "Lisboa" });
    expect(direct.at).toBeUndefined();
  });

  it("remover tira da fila e da caixa postal", async () => {
    const { relay, sync, store } = await started();
    await sync.addProduct("https://loja.com/a", null, { waitMs: 0 });
    await sync.removeQueued(store.queue[0].req);
    expect(store.queue).toEqual([]);
    const sent = await crypto.decrypt(secret, (await queueEvents(relay)).at(-1).content);
    expect(sent.items).toEqual([]);
  });
});

describe("o que fica salvo", () => {
  it("esquecer apaga o pareamento, os dados e a fila", () => {
    const store = new Store(new MemoryStorage());
    store.pairing = { pc: "x" };
    store.snapshot = { products: [] };
    store.lastBeat = 5;
    store.queue = [{ req: "a" }];
    store.forget();
    expect([store.pairing, store.snapshot, store.lastBeat, store.queue]).toEqual([null, null, 0, []]);
  });
});

describe("ações feitas no celular", () => {
  async function pcReply(sync, payload) {
    const content = await crypto.encrypt(secret, payload);
    return crypto.signEvent(pcKey, KIND_SIGNAL, [["p", crypto.publicKey(sync.pairing.me)]], content);
  }

  it("ficam guardadas na hora e também vão direto para o PC", async () => {
    const { relay, sync, store } = await started();
    const answer = await sync.act({ target: "product", id: 3, do: "pause", title: "Cooktop" });
    expect(answer.queued).toBe(true);
    expect(store.queue).toMatchObject([{ kind: "action", target: "product", id: 3, do: "pause" }]);
    const sent = await crypto.decrypt(secret, relay.published.at(-1).content);
    expect(sent).toMatchObject({ t: "add", kind: "action", target: "product", id: 3, do: "pause" });
    expect(sent.at).toBeUndefined();
  });

  it("feita pelo PC, sai da fila quando chega a lista nova", async () => {
    const { relay, sync, store } = await started();
    await sync.act({ target: "product", id: 3, do: "pause" });
    const req = store.queue[0].req;
    relay.deliver(await pcReply(sync, { t: "added", req, ok: true, title: "Cooktop" }));
    await tick();
    expect(store.queue).toMatchObject([{ req, done: true }]);
    relay.deliver(await fromPc(KIND_STORED, "snapshot", { t: "snapshot", data: { generated_at: 10, products: [] } }));
    await tick();
    expect(store.queue).toEqual([]);
  });
});
