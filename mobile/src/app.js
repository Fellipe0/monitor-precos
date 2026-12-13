// O app do celular: telas, leitura do QR code, alertas e o ritmo da sincronização.

import jsQR from "jsqr";
import * as crypto from "./crypto.js";
import { status } from "./status.js";
import { wireChart } from "./chart.js";
import { Store, Sync, linkOnOpen, parsePairing, sharedLink } from "./sync.js";
import { label } from "./queue.js";
import * as views from "./views.js";

const VERSION = globalThis.__APP_VERSION__ || "dev";
const DIRECT_RETRY_MS = 60_000;
const REFRESH_MS = 60_000;

const $ = (id) => document.getElementById(id);
const store = new Store();
let sync = null;
let scanning = null;
let period = "all"; // período do gráfico, como o padrão do PC
let adding = {}; // tela Adicionar produto: link, nome, esperando o PC, erro, item corrigido
let linkWaiting = false; // iPhone no Safari leu o QR code: instalar antes de conectar
let notice = null; // recado no topo da lista ("Pronto: … entrou na lista")

const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
const standalone = () =>
  matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const deviceName = () =>
  ios ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android" : "Navegador";
const pushSupported = () => "PushManager" in window && "Notification" in window && !!navigator.serviceWorker;
const pcOn = () => !!sync && status(sync.state()).tone === "ok";
const showNotice = (text) => {
  notice = { text, until: Date.now() + 60_000 };
};
const alertsOn = () => pushSupported() && Notification.permission === "granted" && !!store.pairing?.push;

// ------------------------------------------------------------------ telas

function render() {
  const pairing = store.pairing;
  const main = $("main");
  const bar = $("status-bar");
  if (!pairing) {
    bar.innerHTML = "";
    main.innerHTML = views.pairingScreen({ ios, standalone: standalone(), error: render.error, linkWaiting });
    $("scan").onclick = scanQr;
    $("paste").onclick = () => pair($("link").value);
    return;
  }
  document.body.dataset.link = sync?.direct ? "direct" : "relay";
  bar.innerHTML = views.statusBar(status(sync ? sync.state() : { snapshot: store.snapshot, online: navigator.onLine }));
  const route = location.hash;
  const snapshot = store.snapshot;
  if (route.startsWith("#/p/")) {
    const id = Number(route.slice(4));
    main.innerHTML = views.productScreen(snapshot?.products.find((p) => p.id === id), Date.now() / 1000, period);
    main.querySelectorAll("[data-period]").forEach((b) => {
      b.onclick = () => {
        period = b.dataset.period;
        render();
      };
    });
    main.querySelectorAll("[data-chart]").forEach(wireChart);
  } else if (route === "#/add") {
    // Novidade do PC (lista, sinal de vida) redesenha a tela: o formulário que já está aberto
    // fica como está, para não apagar o link que a pessoa está digitando.
    const form = $("add-form");
    const key = JSON.stringify([adding.needsTitle, adding.busy, adding.error]);
    if (!form || form.dataset.key !== key) {
      if (form && !adding.busy) {
        adding.url = $("add-url").value;
        adding.title = $("add-title")?.value ?? adding.title;
      }
      main.innerHTML = views.addScreen(adding);
      $("add-form").dataset.key = key;
      $("add-form").onsubmit = (e) => {
        e.preventDefault();
        addProduct($("add-url").value, $("add-title")?.value);
      };
    }
  } else if (route === "#/settings") {
    main.innerHTML = views.settingsScreen({ pairedAt: pairing.pairedAt, alerts: alertsOn(), version: VERSION });
    $("unpair").onclick = unpair;
  } else {
    main.innerHTML = views.listScreen(snapshot, {
      alertsBanner: pushSupported() && !alertsOn() && Notification.permission !== "denied",
      notice: notice && Date.now() < notice.until ? notice.text : null,
      queue: store.queue,
    });
    main.querySelectorAll("[data-remove]").forEach((b) => {
      b.onclick = () => sync?.removeQueued(b.dataset.remove);
    });
    main.querySelectorAll("[data-edit]").forEach((b) => {
      b.onclick = () => {
        const item = store.queue.find((i) => i.req === b.dataset.edit);
        if (!item) return;
        adding = { url: item.url, title: item.title || "", needsTitle: item.needsTitle, error: item.error, editing: item.req };
        location.hash = "#/add";
      };
    });
  }
  const enable = $("enable-alerts");
  if (enable) enable.onclick = enableAlerts;
}

// ------------------------------------------------------------------ pareamento

async function scanQr() {
  render.error = null;
  // Pedido aqui, no toque: o iPhone só pergunta das notificações em resposta a um toque.
  if (pushSupported() && Notification.permission === "default") {
    try { await Notification.requestPermission(); } catch { /* segue sem alertas */ }
  }
  const box = $("scanner");
  const video = $("video");
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
  } catch {
    render.error = "Não consegui abrir a câmera. Permita o acesso à câmera ou cole o link.";
    render();
    return;
  }
  box.hidden = false;
  video.srcObject = stream;
  await video.play();
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const stop = () => {
    scanning = null;
    stream.getTracks().forEach((t) => t.stop());
    box.hidden = true;
  };
  $("scan-cancel").onclick = stop;
  scanning = () => {
    if (!scanning) return;
    if (video.videoWidth) {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      ctx.drawImage(video, 0, 0);
      const code = jsQR(ctx.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height);
      if (code && parsePairing(code.data)) {
        stop();
        pair(code.data);
        return;
      }
    }
    requestAnimationFrame(scanning);
  };
  scanning();
}

async function subscribePush(vapid) {
  if (!pushSupported() || Notification.permission !== "granted") return null;
  const reg = await navigator.serviceWorker.ready;
  const existing = await reg.pushManager.getSubscription();
  const sub = existing || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: crypto.unb64url(vapid) }));
  return sub.toJSON();
}

async function pair(text) {
  const data = parsePairing(text);
  if (!data) {
    render.error = "Esse código não é do Price Monitor. Gere um novo no PC, em Aparelhos.";
    render();
    return;
  }
  let push = null;
  try { push = await subscribePush(data.vapid); } catch { /* alertas ficam para depois */ }
  store.forget();
  store.pairing = { ...data, me: crypto.newPrivateKey(), push, pairedAt: Date.now() / 1000 };
  history.replaceState(null, "", location.pathname + "#/");
  await startSync();
  await sendHello();
}

async function sendHello() {
  const p = store.pairing;
  // O relay pode demorar a conectar: tenta até alguém receber.
  for (let i = 0; i < 20 && sync; i++) {
    if ((await sync.hello(deviceName(), p.push)) > 0) return;
    await new Promise((r) => setTimeout(r, 500));
  }
}

async function enableAlerts() {
  try {
    if (Notification.permission === "default") await Notification.requestPermission();
    const push = await subscribePush(store.pairing.vapid);
    if (!push) {
      alert(ios && !standalone()
        ? "No iPhone, os alertas só funcionam com o app adicionado à Tela de Início."
        : "As notificações estão bloqueadas. Libere nas configurações do navegador.");
      return;
    }
    store.pairing = { ...store.pairing, push };
    await sendHello();
  } catch {
    alert("Não consegui ativar os alertas neste celular.");
  }
  render();
}

async function addProduct(url, title) {
  if (!sync) return;
  const online = pcOn();
  if (adding.editing) await sync.removeQueued(adding.editing);
  adding = { url, title, needsTitle: adding.needsTitle, busy: online };
  render();
  // PC ligado: espera a resposta dele na tela, como antes. Desligado: guarda e volta para a lista.
  const answer = await sync.addProduct(url.trim(), title?.trim(), online ? {} : { waitMs: 0 });
  if (answer.duplicate) {
    adding = {};
    showNotice("Esse link já está guardado, esperando o PC.");
    location.hash = "#/";
  } else if (answer.queued || answer.retry) {
    adding = {};
    showNotice(
      online
        ? "O PC não respondeu a tempo. O produto ficou guardado aqui e vai para ele assim que responder."
        : "Guardado no celular. Vai para o PC assim que ele estiver ligado, com o Price Monitor aberto.",
    );
    location.hash = "#/";
  } else if (answer.ok) {
    adding = {};
    showNotice(
      answer.already
        ? `"${answer.title}" já estava na lista.`
        : `Pronto: "${answer.title}" entrou na lista. O PC já está buscando o mesmo produto nas outras lojas.`,
    ); // a lista redesenha quando chega a versão nova
    location.hash = "#/";
  } else {
    // A recusa também fica em "Aguardando o PC"; corrigindo aqui, o pedido antigo sai.
    const failed = store.queue.find((i) => i.req === answer.req);
    adding = { url, title, needsTitle: !!answer.needs_title || adding.needsTitle, error: answer.error, editing: failed?.req };
  }
  render();
}

// Resposta do PC a um cadastro guardado, que chegou com o app aberto em outra tela ou depois.
function onSettled(item, answer) {
  if (answer.ok) {
    showNotice(answer.already ? `"${answer.title}" já estava na lista.` : `Pronto: "${answer.title}" entrou na lista.`);
  } else if (!answer.retry) {
    showNotice(`"${label(item)}" não entrou na lista: ${answer.error} Corrija em Aguardando o PC.`);
  }
}

function unpair() {
  const waiting = store.queue.length;
  const lost = waiting ? ` ${waiting === 1 ? "O cadastro que ainda espera o PC também se perde." : `Os ${waiting} cadastros que ainda esperam o PC também se perdem.`}` : "";
  if (!confirm(`Desconectar este celular do PC? A lista salva aqui é apagada.${lost}`)) return;
  sync?.stop();
  sync = null;
  store.forget();
  location.hash = "#/";
  render();
}

// ------------------------------------------------------------------ sincronização

async function startSync() {
  sync?.stop();
  sync = new Sync({ pairing: store.pairing, store, onChange: render, onSettled });
  await sync.start();
  render();
  sync.connectDirect().then(render);
}

function tick() {
  if (!sync || document.hidden) return;
  if (sync.direct) sync.refreshDirect();
  else sync.connectDirect().then(render);
}

export async function boot() {
  if (navigator.serviceWorker) navigator.serviceWorker.register("sw.js").catch(() => {});
  // Compartilhar → Price Monitor (Android): o link vem no endereço; vai para Adicionar produto.
  const shared = sharedLink(location.search);
  if (shared) {
    adding = { url: shared };
    history.replaceState(null, "", location.pathname + "#/add");
  }
  // Câmera do celular abrindo o link do QR code direto no navegador.
  const onLink = linkOnOpen({ hash: location.hash, ios, standalone: standalone() });
  if (onLink) {
    const link = location.href;
    history.replaceState(null, "", location.pathname + "#/");
    if (onLink === "pair") await pair(link);
    else linkWaiting = true;
  }
  if (onLink !== "pair" && store.pairing) {
    await startSync();
  }
  render();
  addEventListener("hashchange", render);
  addEventListener("online", render);
  addEventListener("offline", render);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      sync?.reconnect();
      tick();
    }
    render();
  });
  setInterval(render, 30_000);
  setInterval(tick, Math.min(DIRECT_RETRY_MS, REFRESH_MS));
  navigator.serviceWorker?.addEventListener("message", (e) => {
    if (e.data?.open) location.hash = `#/p/${e.data.open}`;
  });
}
