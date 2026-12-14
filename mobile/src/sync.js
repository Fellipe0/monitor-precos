// Sincronização com o PC: relays Nostr (caixa postal, sinal de vida e "olá"), conexão direta
// WebRTC e o que fica salvo no celular. É o par de app/mobile/sync.py.

import * as crypto from "./crypto.js";
import * as queue from "./queue.js";

export const KIND_SIGNAL = 21059;
export const KIND_STORED = 30078;
const STUN = [{ urls: "stun:stun.l.google.com:19302" }];
const ANSWER_TIMEOUT_MS = 12000;
// O PC lê a página da loja antes de responder: pode levar quase um minuto.
const ADD_TIMEOUT_MS = 90000;
// Item esperando o PC é mandado de novo, direto, a cada sinal de vida, mas não mais que isso.
const RESEND_S = 5 * 60;

// ------------------------------------------------------------------ pareamento

export function parsePairing(text) {
  const match = /#p=([A-Za-z0-9_-]+)/.exec(text || "");
  if (!match) return null;
  try {
    const data = JSON.parse(new TextDecoder().decode(crypto.unb64url(match[1])));
    if (data.v !== 1 || !/^[0-9a-f]{64}$/.test(data.pc) || !data.k || !Array.isArray(data.r)) {
      return null;
    }
    return data;
  } catch {
    return null;
  }
}

// Compartilhar no Android (share_target do manifest): o app da loja manda o link no "url" ou
// no meio do texto ("Olha esse produto https://…").
export function sharedLink(search) {
  const params = new URLSearchParams(search || "");
  for (const value of [params.get("url"), params.get("text"), params.get("title")]) {
    const match = /https?:\/\/[^\s"'<>]+/.exec(value || "");
    if (match) return match[0];
  }
  return null;
}

// O que fazer ao abrir com o link do QR code (#p=…), lido pela câmera do celular: conectar na
// hora, ou, no iPhone fora da tela inicial, pedir para instalar antes. O app instalado no iPhone
// não vê o que o Safari guardou, e o código serve para um aparelho só: conectar no Safari o gastaria.
export function linkOnOpen({ hash, ios, standalone }) {
  if (!(hash || "").startsWith("#p=")) return null;
  return ios && !standalone ? "install" : "pair";
}

// ------------------------------------------------------------------ o que fica no celular

export class Store {
  constructor(storage = globalThis.localStorage) {
    this.storage = storage;
  }
  #get(key) {
    try {
      return JSON.parse(this.storage.getItem(`pm.${key}`) || "null");
    } catch {
      return null;
    }
  }
  #set(key, value) {
    if (value == null) this.storage.removeItem(`pm.${key}`);
    else this.storage.setItem(`pm.${key}`, JSON.stringify(value));
  }
  get pairing() { return this.#get("pairing"); }
  set pairing(v) { this.#set("pairing", v); }
  get snapshot() { return this.#get("snapshot"); }
  set snapshot(v) { this.#set("snapshot", v); }
  get lastBeat() { return this.#get("lastBeat") || 0; }
  set lastBeat(v) { this.#set("lastBeat", v); }
  // Cadastros esperando o PC (queue.js).
  get queue() { return this.#get("queue") || []; }
  set queue(v) { this.#set("queue", v?.length ? v : null); }
  forget() {
    for (const key of ["pairing", "snapshot", "lastBeat", "queue"]) this.#set(key, null);
  }
}

// Lista da caixa postal sem o histórico (o PC enxuga quando passa do tamanho dos relays):
// o histórico que já estava salvo continua valendo, dos produtos e dos voos.
export function mergeSnapshot(previous, incoming, partial) {
  if (!partial || !previous) return incoming;
  const keep = (before, now) => {
    if (!now) return now;
    const history = new Map((before || []).map((i) => [i.id, i.history]));
    return now.map((i) => (i.history?.length ? i : { ...i, history: history.get(i.id) || [] }));
  };
  return {
    ...incoming,
    products: keep(previous.products, incoming.products),
    flights: keep(previous.flights, incoming.flights),
  };
}

// ------------------------------------------------------------------ relays

class Relays {
  constructor(urls, onEvent, WebSocketImpl) {
    this.urls = urls;
    this.onEvent = onEvent;
    this.WebSocketImpl = WebSocketImpl;
    this.sockets = new Map();
    this.all = new Set(); // inclusive os que ainda estão conectando
    this.filters = [];
    this.seen = new Set();
    this.sticky = new Map(); // eventos guardados que vão de novo a cada conexão (a fila)
    this.closed = false;
  }
  start() {
    for (const url of this.urls) this.#open(url, 1000);
  }
  #open(url, delay) {
    if (this.closed) return;
    let ws;
    try {
      ws = new this.WebSocketImpl(url);
      this.all.add(ws);
    } catch {
      setTimeout(() => this.#open(url, Math.min(delay * 2, 60000)), delay);
      return;
    }
    ws.onopen = () => {
      this.sockets.set(url, ws);
      ws.send(JSON.stringify(["REQ", "pm", ...this.filters]));
      for (const ev of this.sticky.values()) ws.send(JSON.stringify(["EVENT", ev]));
    };
    ws.onmessage = (m) => {
      let msg;
      try {
        msg = JSON.parse(m.data);
      } catch {
        return;
      }
      const ev = msg[2];
      if (msg[0] === "EVENT" && ev && !this.seen.has(ev.id) && crypto.verifyEvent(ev)) {
        this.seen.add(ev.id);
        this.onEvent(ev);
      }
    };
    ws.onclose = () => {
      this.all.delete(ws);
      if (this.sockets.get(url) === ws) this.sockets.delete(url);
      if (!this.closed && !ws.retired) setTimeout(() => this.#open(url, Math.min(delay * 2, 60000)), delay);
    };
    ws.onerror = () => {};
  }
  // Publica agora e de novo a cada conexão nova, até ser trocado pelo próximo de mesmo nome.
  publishSticky(name, ev) {
    this.sticky.set(name, ev);
    return this.publish(ev);
  }
  publish(ev) {
    let sent = 0;
    for (const ws of this.sockets.values()) {
      if (ws.readyState === 1) {
        ws.send(JSON.stringify(["EVENT", ev]));
        sent++;
      }
    }
    return sent;
  }
  // O celular volta do segundo plano com conexões mortas (o iPhone e o Android derrubam sem
  // avisar): fecha todas e abre de novo na hora, o que pede de novo a lista e o sinal de vida.
  reconnect() {
    for (const ws of this.all) {
      ws.retired = true;
      try { ws.close(); } catch { /* já fechada */ }
    }
    this.all.clear();
    this.sockets.clear();
    for (const url of this.urls) this.#open(url, 1000);
  }
  connected() {
    return this.sockets.size;
  }
  close() {
    this.closed = true;
    for (const ws of this.sockets.values()) ws.close();
  }
}

// ------------------------------------------------------------------ sincronização

export class Sync {
  constructor({ pairing, store, onChange = () => {}, onSettled = () => {}, WebSocketImpl, RTCImpl, now }) {
    this.pairing = pairing;
    this.secret = crypto.unb64url(pairing.k);
    this.store = store;
    this.onChange = onChange;
    this.onSettled = onSettled; // resposta do PC a um cadastro que ninguém está esperando na tela
    this.WebSocketImpl = WebSocketImpl || globalThis.WebSocket;
    this.RTCImpl = RTCImpl || globalThis.RTCPeerConnection;
    this.now = now || (() => Date.now() / 1000);
    this.direct = false;
    this.startedAt = this.now();
    this.peer = null;
    this.channel = null;
    this.pendingAdds = new Map(); // pedido → função que entrega a resposta do PC
    this.lastSent = new Map(); // pedido → quando foi mandado direto pela última vez
  }

  async start() {
    this.tags = {
      snapshot: await crypto.channelTag(this.secret, "snapshot"),
      beat: await crypto.channelTag(this.secret, "beat"),
      hello: await crypto.channelTag(this.secret, "hello"),
      queue: await crypto.channelTag(this.secret, "queue"),
      done: await crypto.channelTag(this.secret, "done"),
    };
    this.relays = new Relays(this.pairing.r, (ev) => this.#onEvent(ev), this.WebSocketImpl);
    this.relays.filters = [
      { kinds: [KIND_STORED], authors: [this.pairing.pc], "#d": [this.tags.snapshot, this.tags.beat, this.tags.done] },
      { kinds: [KIND_SIGNAL], "#p": [crypto.publicKey(this.pairing.me)], since: Math.floor(this.now()) - 60 },
    ];
    if (this.store.queue.length) await this.#publishQueue();
    this.relays.start();
  }

  // Voltou para o app: procura o PC de novo (relays novos e alguns segundos de "procurando").
  reconnect() {
    this.startedAt = this.now();
    this.relays?.reconnect();
  }

  stop() {
    this.relays?.close();
    this.#closePeer();
  }

  state() {
    return {
      direct: this.direct,
      snapshot: this.store.snapshot,
      lastBeat: this.store.lastBeat,
      online: globalThis.navigator?.onLine ?? true,
      startedAt: this.startedAt,
    };
  }

  // "Olá" para o PC: termina o pareamento e leva a assinatura das notificações.
  async hello(name, push) {
    const content = await crypto.encrypt(this.secret, { t: "hello", name, push: push || null });
    const ev = crypto.signEvent(this.pairing.me, KIND_STORED, [["d", this.tags.hello]], content);
    this.lastHello = ev;
    return this.relays.publish(ev);
  }

  // "Adicionar produto": o pedido fica guardado no celular (fila nos relays, que o PC lê ao
  // ligar) e também vai direto para o PC. Com o PC ligado, espera a resposta por até waitMs:
  // { ok, id, title, error, needs_title, already }. Sem resposta a tempo: { queued: true }.
  addProduct(url, title, options) {
    return this.#submit({ kind: "product", url, title: title || null }, options);
  }

  // "Adicionar voo": { origin, destination, outbound, return_date, adults, children, infants,
  // nonstop }. O PC cadastra como o formulário da aba Voos; mesmo caminho do produto.
  addFlight(fields, options) {
    return this.#submit({ kind: "flight", ...fields }, options);
  }

  // Ação na tela (pausar, comprado, lixeira, restaurar, alerta, bloquear loja):
  // { target: "product" | "flight" | "store", id, do, pct?, title }. Fica guardada e a tela já
  // mostra o resultado; o PC faz quando receber, ligado agora ou depois. A resposta chega por
  // onSettled (recusa) e a lista nova do PC tira a ação da fila.
  act(fields) {
    return this.#submit({ kind: "action", ...fields }, { waitMs: 0 });
  }

  async #submit(fields, { waitMs = ADD_TIMEOUT_MS } = {}) {
    // O prazo começa antes de cifrar: a resposta tem que vir em waitMs desde o toque.
    const { queue: updated, item, duplicate } = queue.enqueue(this.store.queue, queue.newItem(fields, this.now()));
    if (duplicate) return { queued: true, duplicate: true, item };
    this.store.queue = updated;
    const answer = new Promise((resolve) => {
      if (waitMs <= 0) return resolve({ queued: true, item });
      const timer = setTimeout(() => {
        this.pendingAdds.delete(item.req);
        resolve({ queued: true, item });
      }, waitMs);
      this.pendingAdds.set(item.req, (msg) => {
        clearTimeout(timer);
        resolve(msg);
      });
    });
    await this.#publishQueue();
    if (!(await this.#sendDirect(item)) && this.pendingAdds.has(item.req)) {
      this.pendingAdds.get(item.req)({ queued: true, item });
      this.pendingAdds.delete(item.req);
    }
    return answer;
  }

  async removeQueued(req) {
    this.store.queue = queue.remove(this.store.queue, req);
    await this.#publishQueue();
    this.onChange();
  }

  // A fila inteira, num evento guardado nos relays: o PC lê quando ligar, mesmo com o
  // celular fechado. Vai de novo a cada conexão, caso um relay tenha perdido.
  async #publishQueue() {
    const items = queue.sendable(this.store.queue).map(({ at: _at, note: _note, ...item }) => item);
    const content = await crypto.encrypt(this.secret, { t: "queue", items });
    const ev = crypto.signEvent(this.pairing.me, KIND_STORED, [["d", this.tags.queue]], content);
    return this.relays.publishSticky("queue", ev);
  }

  // Manda um cadastro direto para o PC (evento efêmero): chega na hora se ele estiver ligado.
  async #sendDirect(item) {
    this.lastSent.set(item.req, this.now());
    const { at: _at, note: _note, error: _error, needsTitle: _needsTitle, done: _done, ...fields } = item;
    const message = item.kind === "product"
      ? { t: "add", req: item.req, url: item.url, title: item.title || null } // o PC antigo só lê isto
      : { ...fields, t: "add" };
    const content = await crypto.encrypt(this.secret, message);
    return this.relays.publish(crypto.signEvent(this.pairing.me, KIND_SIGNAL, [["p", this.pairing.pc]], content));
  }

  // O PC deu sinal de vida: manda direto o que está esperando (PC de versão antiga não lê a
  // fila guardada), sem repetir o mesmo pedido em menos de RESEND_S.
  async #resend() {
    const now = this.now();
    for (const item of queue.sendable(this.store.queue)) {
      if (now - (this.lastSent.get(item.req) || 0) >= RESEND_S) await this.#sendDirect(item);
    }
  }

  // Resposta do PC a um cadastro: atualiza a fila e entrega a quem está esperando na tela; se
  // ninguém está, avisa o app (onSettled).
  async #settle(answer) {
    const { queue: updated, item } = queue.settle(this.store.queue, answer);
    const waiting = this.pendingAdds.get(answer.req);
    if (waiting) {
      this.pendingAdds.delete(answer.req);
      waiting(answer);
    }
    if (!item) return;
    this.store.queue = updated;
    await this.#publishQueue();
    if (!waiting) this.onSettled(item, answer);
    this.onChange();
  }

  async #onEvent(ev) {
    if (ev.pubkey !== this.pairing.pc) return;
    let msg;
    try {
      msg = await crypto.decrypt(this.secret, ev.content);
    } catch {
      return;
    }
    if (msg.t === "snapshot" && msg.data) {
      this.#saveSnapshot(msg.data, msg.partial);
    } else if (msg.t === "beat" && typeof msg.at === "number") {
      if (msg.at > this.store.lastBeat) {
        this.store.lastBeat = msg.at;
        this.onChange();
        await this.#resend();
      }
    } else if (msg.t === "added" && typeof msg.req === "string") {
      await this.#settle(msg);
    } else if (msg.t === "done" && Array.isArray(msg.results)) {
      for (const answer of msg.results) await this.#settle(answer);
    } else if (msg.t === "answer" && this.peer && this.awaitingAnswer) {
      this.awaitingAnswer = false;
      await this.peer.setRemoteDescription({ type: "answer", sdp: msg.sdp });
    }
  }

  #saveSnapshot(data, partial) {
    const current = this.store.snapshot;
    if (current && current.generated_at > data.generated_at) return;
    this.store.snapshot = mergeSnapshot(current, data, partial);
    // As ações que o PC já fez vêm nesta lista: saem da fila.
    if (this.store.queue.some((i) => i.done)) this.store.queue = queue.dropDone(this.store.queue);
    // A lista é feita pelo PC na hora em que sai: também vale como sinal de vida.
    if (data.generated_at > this.store.lastBeat) this.store.lastBeat = data.generated_at;
    this.onChange();
  }

  // ---------------------------------------------------------------- conexão direta

  async connectDirect() {
    if (this.direct || this.connecting || !this.RTCImpl) return false;
    this.connecting = true;
    try {
      this.#closePeer();
      const peer = new this.RTCImpl({ iceServers: STUN });
      this.peer = peer;
      const channel = peer.createDataChannel("pm");
      this.#wireChannel(channel);
      await peer.setLocalDescription(await peer.createOffer());
      await waitGathering(peer, 3000);
      const content = await crypto.encrypt(this.secret, { t: "offer", sdp: peer.localDescription.sdp });
      this.awaitingAnswer = true;
      this.relays.publish(
        crypto.signEvent(this.pairing.me, KIND_SIGNAL, [["p", this.pairing.pc]], content),
      );
      return await new Promise((resolve) => {
        const timer = setTimeout(() => resolve(false), ANSWER_TIMEOUT_MS);
        channel.addEventListener("open", () => {
          clearTimeout(timer);
          resolve(true);
        });
      });
    } catch {
      return false;
    } finally {
      this.connecting = false;
    }
  }

  refreshDirect() {
    if (this.channel?.readyState === "open") this.channel.send(JSON.stringify({ t: "get" }));
  }

  #wireChannel(channel) {
    this.channel = channel;
    let parts = [];
    channel.addEventListener("open", () => channel.send(JSON.stringify({ t: "get" })));
    channel.addEventListener("message", (m) => {
      let msg;
      try {
        msg = JSON.parse(m.data);
      } catch {
        return;
      }
      if (msg.t !== "part") return;
      if (msg.i === 0) parts = [];
      parts[msg.i] = msg.data;
      if (parts.filter((p) => p !== undefined).length === msg.of) {
        const whole = JSON.parse(parts.join(""));
        parts = [];
        if (whole.t === "snapshot") {
          this.direct = true;
          this.#saveSnapshot(whole.data, false);
          this.onChange();
        }
      }
    });
    channel.addEventListener("close", () => {
      this.direct = false;
      this.onChange();
    });
  }

  #closePeer() {
    try {
      this.peer?.close();
    } catch {
      /* já fechado */
    }
    this.peer = null;
    this.channel = null;
    this.direct = false;
  }
}

function waitGathering(peer, timeoutMs) {
  return new Promise((resolve) => {
    if (peer.iceGatheringState === "complete") return resolve();
    const timer = setTimeout(resolve, timeoutMs);
    peer.addEventListener("icegatheringstatechange", () => {
      if (peer.iceGatheringState === "complete") {
        clearTimeout(timer);
        resolve();
      }
    });
  });
}
