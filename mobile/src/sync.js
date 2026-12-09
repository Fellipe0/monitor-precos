// Sincronização com o PC: relays Nostr (caixa postal, sinal de vida e "olá"), conexão direta
// WebRTC e o que fica salvo no celular. É o par de app/mobile/sync.py.

import * as crypto from "./crypto.js";

export const KIND_SIGNAL = 21059;
export const KIND_STORED = 30078;
const STUN = [{ urls: "stun:stun.l.google.com:19302" }];
const ANSWER_TIMEOUT_MS = 12000;
// O PC lê a página da loja antes de responder: pode levar quase um minuto.
const ADD_TIMEOUT_MS = 90000;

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
  forget() {
    for (const key of ["pairing", "snapshot", "lastBeat"]) this.#set(key, null);
  }
}

// Lista da caixa postal sem o histórico (o PC enxuga quando passa do tamanho dos relays):
// o histórico que já estava salvo continua valendo.
export function mergeSnapshot(previous, incoming, partial) {
  if (!partial || !previous) return incoming;
  const history = new Map(previous.products.map((p) => [p.id, p.history]));
  return {
    ...incoming,
    products: incoming.products.map((p) =>
      p.history?.length ? p : { ...p, history: history.get(p.id) || [] },
    ),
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
  constructor({ pairing, store, onChange = () => {}, WebSocketImpl, RTCImpl, now }) {
    this.pairing = pairing;
    this.secret = crypto.unb64url(pairing.k);
    this.store = store;
    this.onChange = onChange;
    this.WebSocketImpl = WebSocketImpl || globalThis.WebSocket;
    this.RTCImpl = RTCImpl || globalThis.RTCPeerConnection;
    this.now = now || (() => Date.now() / 1000);
    this.direct = false;
    this.startedAt = this.now();
    this.peer = null;
    this.channel = null;
    this.pendingAdds = new Map(); // pedido → função que entrega a resposta do PC
  }

  async start() {
    this.tags = {
      snapshot: await crypto.channelTag(this.secret, "snapshot"),
      beat: await crypto.channelTag(this.secret, "beat"),
      hello: await crypto.channelTag(this.secret, "hello"),
    };
    this.relays = new Relays(this.pairing.r, (ev) => this.#onEvent(ev), this.WebSocketImpl);
    this.relays.filters = [
      { kinds: [KIND_STORED], authors: [this.pairing.pc], "#d": [this.tags.snapshot, this.tags.beat] },
      { kinds: [KIND_SIGNAL], "#p": [crypto.publicKey(this.pairing.me)], since: Math.floor(this.now()) - 60 },
    ];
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

  // "Adicionar produto": o PC lê o link, salva e responde { ok, id, title, error, needs_title }.
  async addProduct(url, title) {
    // O prazo começa antes de cifrar: a resposta tem que vir em ADD_TIMEOUT_MS desde o toque.
    const req = crypto.newPrivateKey().slice(0, 16);
    const answer = new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pendingAdds.delete(req);
        resolve({
          ok: false,
          error: "O PC não respondeu. Ele precisa estar ligado, com o Price Monitor aberto.",
        });
      }, ADD_TIMEOUT_MS);
      this.pendingAdds.set(req, (msg) => {
        clearTimeout(timer);
        resolve(msg);
      });
    });
    const content = await crypto.encrypt(this.secret, { t: "add", req, url, title: title || null });
    const ev = crypto.signEvent(this.pairing.me, KIND_SIGNAL, [["p", this.pairing.pc]], content);
    if (this.pendingAdds.has(req) && !this.relays.publish(ev)) {
      this.pendingAdds.get(req)({ ok: false, error: "Sem conexão com a internet agora. Tente de novo." });
      this.pendingAdds.delete(req);
    }
    return answer;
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
      }
    } else if (msg.t === "added" && this.pendingAdds.has(msg.req)) {
      const deliver = this.pendingAdds.get(msg.req);
      this.pendingAdds.delete(msg.req);
      deliver(msg);
    } else if (msg.t === "answer" && this.peer && this.awaitingAnswer) {
      this.awaitingAnswer = false;
      await this.peer.setRemoteDescription({ type: "answer", sdp: msg.sdp });
    }
  }

  #saveSnapshot(data, partial) {
    const current = this.store.snapshot;
    if (current && current.generated_at > data.generated_at) return;
    this.store.snapshot = mergeSnapshot(current, data, partial);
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
