// Prova de conceito do app de celular: conversa com o PC pelos relays Nostr, tenta a conexão
// direta (WebRTC) e, se não der, lê a "caixa postal" cifrada. Descartável.

import { schnorr } from "@noble/curves/secp256k1";
import { sha256 } from "@noble/hashes/sha256";
import { bytesToHex, hexToBytes, randomBytes } from "@noble/hashes/utils";
import jsQR from "jsqr";

const KIND_SIGNAL = 21059;
const KIND_MAILBOX = 30078;
const STUN = "stun:stun.l.google.com:19302";
const DIRECT_TIMEOUT_MS = 15000;
const ONLINE_WINDOW_S = 12 * 60; // a caixa postal é renovada a cada 5 min com o PC ligado

const $ = (id) => document.getElementById(id);
const enc = new TextEncoder();
const dec = new TextDecoder();

// ------------------------------------------------------------------ utilidades

const b64url = (bytes) =>
  btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64url = (text) => {
  const s = text.replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(s + "=".repeat((4 - (s.length % 4)) % 4)), (c) => c.charCodeAt(0));
};

const t0 = performance.now();
function diag(text) {
  const line = `${((performance.now() - t0) / 1000).toFixed(1)}s ${text}`;
  console.log(line);
  const box = $("diag");
  if (box) box.textContent += line + "\n";
}

const money = (v) =>
  v == null ? "—" : Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });

function ago(seconds) {
  const s = Math.max(0, Date.now() / 1000 - seconds);
  if (s < 90) return "agora há pouco";
  if (s < 3600) return `há ${Math.round(s / 60)} min`;
  if (s < 86400) return `há ${Math.round(s / 3600)} h`;
  return `há ${Math.round(s / 86400)} dia(s)`;
}

const when = (seconds) =>
  new Date(seconds * 1000).toLocaleString("pt-BR", {
    weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
  });

// ------------------------------------------------------------------ estado salvo no aparelho

const store = {
  get pairing() { return JSON.parse(localStorage.getItem("pm.pairing") || "null"); },
  set pairing(v) { localStorage.setItem("pm.pairing", JSON.stringify(v)); },
  get snapshot() { return JSON.parse(localStorage.getItem("pm.snapshot") || "null"); },
  set snapshot(v) { localStorage.setItem("pm.snapshot", JSON.stringify(v)); },
  get mailboxAt() { return Number(localStorage.getItem("pm.mailboxAt") || 0); },
  set mailboxAt(v) { localStorage.setItem("pm.mailboxAt", String(v)); },
  get myKey() {
    let k = localStorage.getItem("pm.key");
    if (!k) { k = bytesToHex(randomBytes(32)); localStorage.setItem("pm.key", k); }
    return k;
  },
};

// ------------------------------------------------------------------ Nostr e criptografia

const mySecret = () => hexToBytes(store.myKey);
const myPub = () => bytesToHex(schnorr.getPublicKey(mySecret()));

function eventId(ev) {
  const serial = JSON.stringify([0, ev.pubkey, ev.created_at, ev.kind, ev.tags, ev.content]);
  return bytesToHex(sha256(enc.encode(serial)));
}

function signEvent(kind, tags, content) {
  const ev = { pubkey: myPub(), created_at: Math.floor(Date.now() / 1000), kind, tags, content };
  ev.id = eventId(ev);
  ev.sig = bytesToHex(schnorr.sign(hexToBytes(ev.id), mySecret()));
  return ev;
}

function verifyEvent(ev) {
  return eventId(ev) === ev.id && schnorr.verify(hexToBytes(ev.sig), hexToBytes(ev.id), hexToBytes(ev.pubkey));
}

async function aesKey(secret) {
  return crypto.subtle.importKey("raw", secret, "AES-GCM", false, ["encrypt", "decrypt"]);
}

async function encrypt(secret, payload) {
  const nonce = randomBytes(12);
  const data = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce }, await aesKey(secret), enc.encode(JSON.stringify(payload))),
  );
  const out = new Uint8Array(12 + data.length);
  out.set(nonce);
  out.set(data, 12);
  return b64url(out);
}

async function decrypt(secret, content) {
  const raw = unb64url(content);
  const data = await crypto.subtle.decrypt({ name: "AES-GCM", iv: raw.slice(0, 12) }, await aesKey(secret), raw.slice(12));
  return JSON.parse(dec.decode(data));
}

async function channelTag(secret) {
  const prefix = enc.encode("price-monitor/mailbox");
  const buf = new Uint8Array(prefix.length + secret.length);
  buf.set(prefix);
  buf.set(secret, prefix.length);
  return "pm-" + bytesToHex(sha256(buf)).slice(0, 32);
}

class Relays {
  constructor(urls, onEvent) {
    this.urls = urls;
    this.onEvent = onEvent;
    this.sockets = new Map();
    this.filters = [];
    this.seen = new Set();
  }
  start() { this.urls.forEach((u) => this.open(u, 1000)); }
  open(url, delay) {
    const ws = new WebSocket(url);
    ws.onopen = () => {
      diag(`relay conectado: ${url}`);
      this.sockets.set(url, ws);
      this.filters.forEach((f, n) => ws.send(JSON.stringify(["REQ", `s${n}`, f])));
    };
    ws.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg[0] === "EVENT" && msg[2] && !this.seen.has(msg[2].id) && verifyEvent(msg[2])) {
        this.seen.add(msg[2].id);
        this.onEvent(msg[2], url);
      } else if (msg[0] === "OK" && !msg[2]) diag(`relay ${url} recusou: ${msg[3]}`);
    };
    ws.onclose = () => {
      this.sockets.delete(url);
      setTimeout(() => this.open(url, Math.min(delay * 2, 60000)), delay);
    };
  }
  publish(ev) {
    let n = 0;
    for (const ws of this.sockets.values()) if (ws.readyState === 1) { ws.send(JSON.stringify(["EVENT", ev])); n++; }
    return n;
  }
  whenAny(timeoutMs = 8000) {
    return new Promise((resolve) => {
      const start = Date.now();
      const tick = () => (this.sockets.size || Date.now() - start > timeoutMs ? resolve(this.sockets.size) : setTimeout(tick, 100));
      tick();
    });
  }
}

// ------------------------------------------------------------------ tela

let direct = false;
let mailboxSnapshot = null;
let route = "";

function render() {
  const snap = store.snapshot;
  const status = $("status");
  const now = Date.now() / 1000;
  if (!navigator.onLine) {
    status.className = "status off";
    status.textContent = snap ? `Sem internet no celular. Mostrando dados salvos de ${when(snap.generated_at)}.` : "Sem internet no celular.";
  } else if (direct) {
    status.className = "status ok";
    status.textContent = `PC conectado · conexão direta · atualizado ${ago(snap.generated_at)}`;
  } else if (store.mailboxAt && now - store.mailboxAt < ONLINE_WINDOW_S) {
    status.className = "status ok";
    status.textContent = `PC ligado · pela caixa postal · atualizado ${ago(store.mailboxAt)}`;
  } else if (snap) {
    const since = Math.max(store.mailboxAt || 0, snap.generated_at);
    status.className = "status warn";
    status.textContent = `PC desligado ou app fechado desde ${when(since)}. Os preços não estão sendo atualizados; você está vendo a última sincronização.`;
  } else {
    status.className = "status off";
    status.textContent = "Conectando ao PC…";
  }
  const list = $("list");
  list.innerHTML = "";
  for (const p of snap?.products || []) {
    const li = document.createElement("li");
    const diff = p.best_price && p.reference_price ? (Number(p.best_price) / Number(p.reference_price) - 1) * 100 : null;
    li.innerHTML = `<div class="title"></div><div class="price"><b>${money(p.best_price)}</b> <span class="store"></span>
      ${diff == null ? "" : `<span class="${diff < 0 ? "down" : "up"}">${diff > 0 ? "+" : ""}${diff.toFixed(0)}%</span>`}</div>
      <div class="ref">Valor médio ${money(p.reference_price)}${p.status !== "monitoring" ? " · " + p.status : ""}</div>`;
    li.querySelector(".title").textContent = p.title;
    li.querySelector(".store").textContent = p.best_store ? `em ${p.best_store}` : "";
    if (p.best_url) li.onclick = () => window.open(p.best_url, "_blank");
    list.appendChild(li);
  }
  if (snap?.last_check_at) $("lastcheck").textContent = `Última verificação no PC: ${typeof snap.last_check_at === "number" ? when(snap.last_check_at) : snap.last_check_at}`;
  $("route").textContent = route;
}

// ------------------------------------------------------------------ pareamento

function parsePairing(text) {
  const m = /#p=([A-Za-z0-9_-]+)/.exec(text);
  if (!m) return null;
  return JSON.parse(dec.decode(unb64url(m[1])));
}

async function scanQr() {
  const video = $("video");
  $("scanner").hidden = false;
  const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
  video.srcObject = stream;
  await video.play();
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  return new Promise((resolve) => {
    const tick = () => {
      if (video.videoWidth) {
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        ctx.drawImage(video, 0, 0);
        const code = jsQR(ctx.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height);
        if (code && parsePairing(code.data)) {
          stream.getTracks().forEach((t) => t.stop());
          $("scanner").hidden = true;
          return resolve(code.data);
        }
      }
      requestAnimationFrame(tick);
    };
    tick();
  });
}

async function pushSubscription(vapid) {
  if (!("PushManager" in window) || !navigator.serviceWorker) return null;
  const permission = await Notification.requestPermission();
  diag(`permissão de notificação: ${permission}`);
  if (permission !== "granted") return null;
  const reg = await navigator.serviceWorker.ready;
  const sub = (await reg.pushManager.getSubscription()) ||
    (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: unb64url(vapid) }));
  return sub.toJSON();
}

async function pair(text) {
  const p = parsePairing(text);
  if (!p) return alert("Esse QR code não é de pareamento do Price Monitor.");
  let push = null;
  try { push = await pushSubscription(p.vapid); } catch (e) { diag(`push indisponível: ${e.message}`); }
  store.pairing = p;
  await start();
  await relays.whenAny();
  const secret = unb64url(p.k);
  const name = /iPhone|iPad/.test(navigator.userAgent) ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android" : "Navegador";
  relays.publish(signEvent(KIND_SIGNAL, [["p", p.pc]], await encrypt(secret, { t: "hello", name, push })));
  diag("pareamento enviado ao PC");
}

// ------------------------------------------------------------------ conexão

let relays = null;
let peer = null;

async function onEvent(ev) {
  const p = store.pairing;
  if (ev.pubkey !== p.pc) return;
  let msg;
  try { msg = await decrypt(unb64url(p.k), ev.content); } catch { return; }
  if (ev.kind === KIND_MAILBOX && msg.t === "snapshot") {
    diag(`caixa postal recebida (de ${when(ev.created_at)})`);
    store.mailboxAt = Math.max(store.mailboxAt, ev.created_at);
    if (!direct && (!store.snapshot || msg.data.generated_at >= store.snapshot.generated_at)) store.snapshot = msg.data;
    mailboxSnapshot = msg.data;
    render();
  } else if (msg.t === "answer" && peer) {
    diag("resposta do PC recebida");
    await peer.setRemoteDescription({ type: "answer", sdp: msg.sdp });
  } else if (msg.t === "welcome") {
    diag("PC confirmou o pareamento");
  }
}

async function connectDirect() {
  const p = store.pairing;
  const started = performance.now();
  peer = new RTCPeerConnection({ iceServers: [{ urls: STUN }] });
  const channel = peer.createDataChannel("pm");
  peer.onconnectionstatechange = () => diag(`conexão direta: ${peer.connectionState}`);
  channel.onopen = () => {
    diag(`canal direto aberto em ${((performance.now() - started) / 1000).toFixed(1)}s`);
    channel.send(JSON.stringify({ t: "get" }));
  };
  channel.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.t === "snapshot") {
      direct = true;
      store.snapshot = msg.data;
      diag("lista recebida pela conexão direta");
      render();
    } else if (msg.t === "route") {
      route = `Caminho: ${msg.info}`;
      diag(route);
      render();
    }
  };
  channel.onclose = () => { direct = false; render(); };
  await peer.setLocalDescription(await peer.createOffer());
  await new Promise((resolve) => {
    if (peer.iceGatheringState === "complete") return resolve();
    peer.onicegatheringstatechange = () => peer.iceGatheringState === "complete" && resolve();
    setTimeout(resolve, 4000);
  });
  relays.publish(signEvent(KIND_SIGNAL, [["p", p.pc]], await encrypt(unb64url(p.k), { t: "offer", sdp: peer.localDescription.sdp })));
  diag("pedido de conexão direta enviado");
  setTimeout(() => { if (!direct) diag("conexão direta não abriu: usando a caixa postal"); }, DIRECT_TIMEOUT_MS);
}

async function start() {
  const p = store.pairing;
  $("pairing").hidden = true;
  $("main").hidden = false;
  render();
  if (relays) return;
  relays = new Relays(p.r, onEvent);
  relays.filters = [
    { kinds: [KIND_SIGNAL], "#p": [myPub()], since: Math.floor(Date.now() / 1000) - 60 },
    { kinds: [KIND_MAILBOX], authors: [p.pc], "#d": [await channelTag(unb64url(p.k))] },
  ];
  relays.start();
  await relays.whenAny();
  await connectDirect();
}

async function pushTest() {
  const p = store.pairing;
  relays.publish(signEvent(KIND_SIGNAL, [["p", p.pc]], await encrypt(unb64url(p.k), { t: "push-test", delay: 10 })));
  diag("pedido de notificação de teste enviado: feche o app e espere ~10 s");
}

// ------------------------------------------------------------------ início

window.addEventListener("load", async () => {
  if (navigator.serviceWorker) navigator.serviceWorker.register("sw.js");
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (/iPhone|iPad/.test(navigator.userAgent) && !standalone) $("ioshint").hidden = false;
  $("scan").onclick = async () => pair(await scanQr());
  $("paste").onclick = () => pair($("link").value);
  $("pushtest").onclick = pushTest;
  $("reconnect").onclick = () => { direct = false; connectDirect(); };
  $("unpair").onclick = () => { localStorage.clear(); location.hash = ""; location.reload(); };
  window.addEventListener("online", render);
  window.addEventListener("offline", render);
  setInterval(render, 30000);
  if (location.hash.startsWith("#p=") && !store.pairing) {
    $("link").value = location.href;
    history.replaceState(null, "", location.pathname);
  }
  if (store.pairing) await start();
});
