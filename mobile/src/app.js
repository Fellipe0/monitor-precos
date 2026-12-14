// O app do celular: telas, leitura do QR code, alertas e o ritmo da sincronização.

import jsQR from "jsqr";
import * as crypto from "./crypto.js";
import { status } from "./status.js";
import { wireChart } from "./chart.js";
import { Store, Sync, linkOnOpen, parsePairing, sharedLink } from "./sync.js";
import { label, withPending } from "./queue.js";
import * as views from "./views.js";

const VERSION = globalThis.__APP_VERSION__ || "dev";
const DIRECT_RETRY_MS = 60_000;
const REFRESH_MS = 60_000;

const $ = (id) => document.getElementById(id);
const store = new Store();
let sync = null;
let scanning = null;
let period = "all"; // período do gráfico, como o padrão do PC
let chartView = "lowest"; // "lowest" (menor preço e média) ou "stores" (Por loja), como no PC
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
  document.body.dataset.paired = pairing ? "true" : "false";
  if (!pairing) {
    $("nav").innerHTML = "";
    bar.innerHTML = "";
    main.innerHTML = views.pairingScreen({ ios, standalone: standalone(), error: render.error, linkWaiting });
    $("scan").onclick = scanQr;
    $("paste").onclick = () => pair($("link").value);
    return;
  }
  document.body.dataset.link = sync?.direct ? "direct" : "relay";
  bar.innerHTML = views.statusBar(status(sync ? sync.state() : { snapshot: store.snapshot, online: navigator.onLine }));
  const route = location.hash;
  $("nav").innerHTML = views.nav(route);
  // O que a pessoa fez aqui e o PC ainda não recebeu já aparece na tela.
  const snapshot = withPending(store.snapshot, store.queue);
  if (route.startsWith("#/p/") || route.startsWith("#/v/")) {
    const id = Number(route.slice(4));
    main.innerHTML = route.startsWith("#/p/")
      ? views.productScreen(snapshot?.products.find((p) => p.id === id), Date.now() / 1000, period, chartView)
      : views.flightScreen(snapshot?.flights?.find((f) => f.id === id), Date.now() / 1000, period, chartView);
    main.querySelectorAll("[data-period]").forEach((b) => {
      b.onclick = () => {
        period = b.dataset.period;
        render();
      };
    });
    main.querySelectorAll("[data-chart-view]").forEach((b) => {
      b.onclick = () => {
        chartView = b.dataset.chartView;
        render();
      };
    });
    main.querySelectorAll("[data-chart]").forEach(wireChart);
  } else if (route === "#/voos") {
    main.innerHTML = views.flightsScreen(snapshot);
  } else if (route === "#/lojas") {
    main.innerHTML = views.storesScreen(snapshot);
    // A cor de cada loja, como no PC: por script, porque a página não aceita estilo inline.
    main.querySelectorAll("[data-hue]").forEach((el) => el.style.setProperty("--hue", el.dataset.hue));
  } else if (route === "#/lixeira") {
    main.innerHTML = views.trashScreen(snapshot);
  } else if (route.startsWith("#/add")) {
    adding.kind = route === "#/add/voo" ? "flight" : "product";
    // Novidade do PC (lista, sinal de vida) redesenha a tela: o formulário que já está aberto
    // fica como está, para não apagar o que a pessoa está digitando.
    const form = $("add-form") || $("flight-form");
    const key = JSON.stringify([adding.kind, adding.needsTitle, adding.busy, adding.error]);
    if (!form || form.dataset.key !== key) {
      if (form && !adding.busy) keepTyped();
      main.innerHTML = views.addScreen(adding);
      wireAddForm(key);
    }
  } else if (route === "#/settings") {
    main.innerHTML = views.settingsScreen({
      pairedAt: pairing.pairedAt,
      alerts: alertsOn(),
      version: VERSION,
      pcVersion: store.snapshot?.pc_version,
    });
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
        if (item.kind === "flight") {
          const { req: _r, at: _a, kind: _k, error, ...flight } = item;
          adding = { kind: "flight", flight, error, editing: item.req };
          location.hash = "#/add/voo";
        } else {
          adding = { url: item.url, title: item.title || "", needsTitle: item.needsTitle, error: item.error, editing: item.req };
          location.hash = "#/add";
        }
      };
    });
  }
  wireActions(main);
  const enable = $("enable-alerts");
  if (enable) enable.onclick = enableAlerts;
}

// ------------------------------------------------------------------ ações

// Botões e formulários com data-act (views.js): a ação fica guardada para o PC e a tela já
// mostra o resultado. Bloquear loja e Comprei pedem confirmação, como no PC.
function wireActions(main) {
  main.querySelectorAll("[data-act]").forEach((el) => {
    const run = async (extra = {}) => {
      const { act, target, id, title, confirm: why } = el.dataset;
      if (why && !confirm(`${el.textContent.trim()}: ${title}?\n\n${why}`)) return;
      if (!sync) return;
      const online = pcOn();
      await sync.act({ target, id: Number(id), do: act, title, ...extra });
      if (!online) showNotice("Guardado no celular. O PC faz isso assim que estiver ligado, com o Price Monitor aberto.");
      // Da lixeira não tem página para ficar: volta para a lista.
      if (act === "trash" && /^#\/[pv]\//.test(location.hash)) {
        location.hash = location.hash.startsWith("#/v/") ? "#/voos" : "#/";
      }
      render();
    };
    if (el.tagName === "FORM") {
      el.onsubmit = (e) => {
        e.preventDefault();
        run({ pct: el.elements.pct.value });
      };
    } else {
      el.onclick = () => run();
    }
  });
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

// O que já está digitado no formulário aberto, para não se perder quando a tela redesenha.
function keepTyped() {
  if ($("add-form")) {
    adding.url = $("add-url").value;
    adding.title = $("add-title")?.value ?? adding.title;
  } else if ($("flight-form")) {
    adding.flight = readFlight();
  }
}

function readFlight() {
  const form = $("flight-form");
  const value = (name) => form.elements[name].value.trim();
  const oneway = form.elements.trip.value === "oneway";
  return {
    origin: value("origin"),
    destination: value("destination"),
    outbound: value("outbound"),
    return_date: oneway ? null : value("return_date") || null,
    adults: Number(value("adults")),
    children: Number(value("children")),
    infants: Number(value("infants")),
    nonstop: form.elements.nonstop.checked,
  };
}

function wireAddForm(key) {
  const product = $("add-form");
  if (product) {
    product.dataset.key = key;
    product.onsubmit = (e) => {
      e.preventDefault();
      addProduct($("add-url").value, $("add-title")?.value);
    };
    return;
  }
  const form = $("flight-form");
  form.dataset.key = key;
  // Trocar origem e destino, e as pessoas (+ e −, até 9, o texto do campo e o "Pronto").
  $("swap-route").onclick = () => {
    [form.elements.origin.value, form.elements.destination.value] = [form.elements.destination.value, form.elements.origin.value];
  };
  $("pax").onclick = (e) => {
    const button = e.target.closest("[data-step]");
    if (!button) return;
    const input = form.elements[button.dataset.for];
    const total = ["adults", "children", "infants"].reduce((sum, n) => sum + Number(form.elements[n].value), 0);
    const step = Number(button.dataset.step);
    const next = Number(input.value) + step;
    if (next < Number(input.min) || (step > 0 && total >= 9)) return;
    input.value = next;
    $("pax-text").textContent = views.paxText(readFlight());
  };
  $("pax-done").onclick = () => { $("pax").open = false; };
  form.onsubmit = (e) => {
    e.preventDefault();
    const flight = readFlight();
    if (form.elements.trip.value === "round" && !flight.return_date) {
      adding = { ...adding, flight, error: "Escolha a data da volta, ou marque Só ida." };
      render();
      return;
    }
    addFlight(flight);
  };
}

async function addProduct(url, title) {
  if (!sync) return;
  const online = pcOn();
  if (adding.editing) await sync.removeQueued(adding.editing);
  adding = { kind: "product", url, title, needsTitle: adding.needsTitle, busy: online };
  render();
  // PC ligado: espera a resposta dele na tela, como antes. Desligado: guarda e volta para a lista.
  const answer = await sync.addProduct(url.trim(), title?.trim(), online ? {} : { waitMs: 0 });
  answered(answer, online, () => ({ kind: "product", url, title, needsTitle: !!answer.needs_title || adding.needsTitle }));
}

async function addFlight(flight) {
  if (!sync) return;
  const online = pcOn();
  if (adding.editing) await sync.removeQueued(adding.editing);
  adding = { kind: "flight", flight, busy: online };
  render();
  const answer = await sync.addFlight(flight, online ? {} : { waitMs: 0 });
  answered(answer, online, () => ({ kind: "flight", flight }));
}

// A resposta do "Adicionar": guardado, já estava, entrou, ou recusado (fica no formulário).
function answered(answer, online, refused) {
  const what = adding.kind === "flight" ? "O voo" : "O produto";
  if (answer.duplicate) {
    adding = {};
    showNotice("Isso já está guardado, esperando o PC.");
    location.hash = "#/";
  } else if (answer.queued || answer.retry) {
    adding = {};
    showNotice(
      online
        ? `O PC não respondeu a tempo. ${what} ficou guardado aqui e vai para ele assim que responder.`
        : "Guardado no celular. Vai para o PC assim que ele estiver ligado, com o Price Monitor aberto.",
    );
    location.hash = "#/";
  } else if (answer.ok) {
    adding = {};
    showNotice(
      answer.already
        ? `"${answer.title}" já estava na lista.`
        : `Pronto: "${answer.title}" entrou na lista.${what === "O produto" ? " O PC já está buscando o mesmo produto nas outras lojas." : ""}`,
    ); // a lista redesenha quando chega a versão nova
    location.hash = "#/";
  } else {
    // A recusa também fica em "Aguardando o PC"; corrigindo aqui, o pedido antigo sai.
    const failed = store.queue.find((i) => i.req === answer.req);
    adding = { ...refused(), error: answer.error, editing: failed?.req };
  }
  render();
}

// Resposta do PC a um cadastro guardado, que chegou com o app aberto em outra tela ou depois.
let settled = []; // nomes do que o PC cadastrou desde o último aviso
function onSettled(item, answer) {
  if (item.kind === "action") {
    // Deu certo: a tela já mostrava, e a lista nova do PC confirma. Recusa: avisa.
    if (!answer.ok && !answer.retry) {
      settled = [];
      showNotice(`O PC não fez "${label(item)}": ${answer.error} Remova em Aguardando o PC.`);
    }
    return;
  }
  if (answer.ok) {
    if (!(notice && Date.now() < notice.until && settled.length)) settled = [];
    settled.push(answer.title);
    const names = settled.map((t) => `"${t}"`);
    const list = names.length > 1 ? `${names.slice(0, -1).join(", ")} e ${names.at(-1)}` : names[0];
    showNotice(`Pronto: ${list} ${names.length > 1 ? "entraram" : "entrou"} na lista.`);
  } else if (!answer.retry) {
    settled = [];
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
    if (typeof e.data?.route === "string" && e.data.route.startsWith("#/")) location.hash = e.data.route;
  });
}
