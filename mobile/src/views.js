// Telas do app do celular, com o HTML e as classes das telas do PC (app/web/templates): o CSS é
// o mesmo do desktop (app/web/static/app.css, copiado no build), na largura de celular.
// Texto sempre escapado: nomes de produto e de loja vêm de páginas de terceiros.

import { chartSvg, PERIODS, sinceDay } from "./chart.js";
import { ago, money, when } from "./format.js";
import { esc } from "./esc.js";
import { label } from "./queue.js";

export { esc };

// Só links http(s) viram botão: nada de javascript: vindo de uma página de loja.
const safeUrl = (url) => (/^https?:\/\//i.test(url || "") ? url : null);

const STATUS = { monitoring: "Monitorando", paused: "Pausado", purchased: "Comprado" };

// Ícones do menu do PC (partials/ui.html, traço de 1.8).
const ICONS = {
  tag: `<path d="M3 4v7l9.5 9.5a1.5 1.5 0 0 0 2.1 0l5.9-5.9a1.5 1.5 0 0 0 0-2.1L11 3H4a1 1 0 0 0-1 1z"/><circle cx="7.5" cy="7.5" r="1.3"/>`,
  plus: `<path d="M12 5v14M5 12h14"/>`,
  settings: `<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>`,
  store: `<path d="M4 10v9a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-9M3 4h18l-1.2 4.6a2.5 2.5 0 0 1-4.8 0 3 3 0 0 1-6 0 2.5 2.5 0 0 1-4.8 0z"/><path d="M10 20v-5h4v5"/>`,
  plane: `<path d="M10.5 13.5 3 11l1.5-1.5 8 .5 4-4.5a2.1 2.1 0 0 1 3 3L15 12.5l.5 8L14 22l-2.5-7.5L8 18v2.5L6.5 22l-1-3.5L2 17.5 3.5 16H6l3.5-3.5z"/>`,
  trash: `<path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/>`,
  chevron: `<path d="m6 9 6 6 6-6"/>`,
};

export function icon(name, size = 20) {
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true" fill="none"
    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
}

// Desvio do valor médio, como o do PC: abaixo verde (−x,x%), até 1% cinza, acima vermelho.
export function deviation(value) {
  if (value == null) return "";
  const n = Number(value);
  const kind = Math.abs(n) < 1 ? "avg" : n < 0 ? "below" : "above";
  const title = kind === "avg" ? "Na média" : kind === "below" ? "Abaixo" : "Acima";
  const text = `${n < 0 ? "−" : "+"}${Math.abs(n).toFixed(1).replace(".", ",")}%`;
  return `<span class="dev dev-${kind}" title="${title} do valor médio">${text}</span>`;
}

const pct1 = (value) => `${Number(value).toFixed(1).replace(".", ",")}%`;
const alertPrice = (p) =>
  p.reference && p.threshold ? (Number(p.reference) * (1 - Number(p.threshold) / 100)).toFixed(2) : null;

// Ações (app.js liga os botões pelo data-act): o que a pessoa faz fica guardado para o PC e a
// tela já mostra o resultado, com a marca "Aguardando o PC".
const PENDING = `<span class="tag tag-pending">Aguardando o PC</span>`;
const actOn = (target, item) =>
  `data-target="${target}" data-id="${Number(item.id)}" data-title="${esc(item.title ?? item.name ?? "")}"`;

function statusSwitch(target, item) {
  const on = item.status === "monitoring";
  return `<button type="button" class="switch" role="switch" aria-checked="${on}"
      aria-label="Monitorar ${esc(item.title)}" data-act="${on ? "pause" : "monitor"}" ${actOn(target, item)}>
      <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
      <span class="switch-label">${on ? "Monitorando" : "Pausado"}</span></button>`;
}

// Botões da página do produto ou do voo, como os do PC (sem "Checar agora" nem apagar de vez).
function heroActions(target, item, extra = "") {
  const active = item.status === "monitoring" || item.status === "paused";
  return `<div class="hero-actions">
      ${extra}
      ${item.status === "purchased" ? `<button type="button" class="btn btn-ghost" data-act="monitor" ${actOn(target, item)}>Voltar a monitorar</button>` : ""}
      ${active ? `<button type="button" class="btn btn-ghost" data-act="purchased" ${actOn(target, item)}
        data-confirm="O monitoramento termina e as vagas ficam livres. O histórico fica.">Comprei</button>` : ""}
      <form class="threshold" data-act="threshold" ${actOn(target, item)}>
        <label for="pct">Alertar com</label>
        <input id="pct" name="pct" type="number" step="0.5" min="0.5" max="89" required value="${esc(item.threshold ?? "")}">
        <span>% abaixo</span>
        <button type="submit" class="btn btn-ghost btn-sm">Salvar</button>
      </form>
      <button type="button" class="btn btn-ghost btn-danger-text push-right" data-act="trash" ${actOn(target, item)}>${icon("trash", 16)} Lixeira</button>
    </div>`;
}

// Menu de baixo do PC, com as abas que existem no celular (Ajustes no lugar de Aparelhos).
export function nav(route) {
  const flights = route.startsWith("#/voos") || route.startsWith("#/v/") || route === "#/add/voo";
  const items = [
    ["#/", "tag", "Produtos", !flights && (route === "#/" || route === "" || route.startsWith("#/p/") || route.startsWith("#/add"))],
    ["#/voos", "plane", "Voos", flights],
    ["#/lojas", "store", "Lojas", route === "#/lojas"],
    ["#/lixeira", "trash", "Lixeira", route === "#/lixeira"],
    ["#/settings", "settings", "Ajustes", route === "#/settings"],
  ];
  return items
    .map(([href, ic, text, on]) => `<a href="${href}"${on ? ' aria-current="page"' : ""}>
      <span class="nav-icon">${icon(ic)}</span><span class="nav-label">${text}</span></a>`)
    .join("");
}

// A faixa do PC: ligado (discreta) ou desligado/sem internet (aviso amarelo, como os do PC).
export function statusBar(s) {
  const tone = s.tone === "ok" ? "status ok" : `flash flash-warn status ${s.tone}`;
  return `<div class="${tone}" role="status">${esc(s.text)}</div>`;
}

export function pairingScreen({ standalone, ios, error, linkWaiting }) {
  const installHint =
    ios && !standalone
      ? `<div class="flash flash-warn hint"><b>Instale primeiro.</b> Toque em Compartilhar
         <span aria-hidden="true">⎙</span> e em <b>Adicionar à Tela de Início</b>. Depois abra o
         Price Monitor pelo ícone e leia o QR code de lá: no iPhone, os alertas só funcionam assim.
         ${linkWaiting ? "O QR code que você leu continua valendo por alguns minutos: use o mesmo." : ""}</div>`
      : "";
  return `
    <header class="page-head"><div>
      <h1>Ver os preços no celular</h1>
      <p>A lista, os preços e os alertas do seu PC, aqui. Sem conta e sem servidor.</p>
    </div></header>
    ${installHint}
    <section class="panel pair">
      <ol class="pairing-steps">
        <li>No PC, abra o Price Monitor, vá em <b>Aparelhos</b> e clique em <b>Adicionar aparelho</b>.</li>
        <li>Toque em <b>Ler QR code</b> e aponte para o código da tela do PC.</li>
      </ol>
      ${error ? `<div class="error" role="alert">${esc(error)}</div>` : ""}
      <button id="scan" class="btn btn-primary wide">Ler QR code</button>
      <details class="paste">
        <summary>Não consegue ler? Cole o link</summary>
        <textarea id="link" rows="3" placeholder="https://…#p=…"></textarea>
        <button id="paste" class="btn btn-ghost">Conectar com o link</button>
      </details>
    </section>
    <div id="scanner" class="scanner" hidden>
      <video id="video" playsinline muted></video>
      <button id="scan-cancel" class="btn btn-ghost">Cancelar</button>
    </div>`;
}

function productRow(p) {
  const best = p.best;
  const stores = new Set((p.offers || []).map((o) => o.store)).size;
  const checked = Math.max(0, ...(p.offers || []).map((o) => o.checked_at || 0));
  const alert = alertPrice(p);
  return `
    <article class="row-card${p.status === "monitoring" ? "" : " is-off"}">
      <div class="thumb">${safeUrl(p.image) ? `<img src="${esc(p.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span aria-hidden="true">📦</span>`}</div>
      <div class="row-info">
        <h3><a class="stretched" href="#/p/${Number(p.id)}">${esc(p.title)}</a></h3>
        <p class="sub">${stores} ${stores === 1 ? "loja" : "lojas"}${checked ? ` · verificado ${when(checked)}` : ""}
          ${p.status === "purchased" ? `<span class="tag tag-purchased">Comprado</span>` : ""}${p.pending ? PENDING : ""}</p>
      </div>
      <div class="row-stats">
        <div class="stat stat-best">
          <span class="stat-label">Menor preço</span>
          <span class="stat-value">${money(best?.price)}</span>
          <span class="stat-hint">${best ? esc(best.store) : "sem oferta ainda"} ${deviation(p.deviation)}</span>
        </div>
        <div class="stat">
          <span class="stat-label">Valor médio</span>
          <span class="stat-value">${money(p.reference)}</span>
          <span class="stat-hint">${alert ? `alerta em ${money(alert)}` : "&nbsp;"}</span>
        </div>
      </div>
    </article>`;
}

// Cadastros feitos no celular que o PC ainda não recebeu (ou recusou).
function queueThumb(i) {
  const what = i.kind === "action" ? i.target : i.kind;
  if (what === "flight") return `<div class="thumb thumb-plane">${icon("plane", 26)}</div>`;
  if (what === "store") return `<div class="thumb">${icon("store", 24)}</div>`;
  return `<div class="thumb"><span aria-hidden="true">📦</span></div>`;
}

function queueSection(queue) {
  queue = (queue || []).filter((i) => !i.done); // o PC já fez: só falta a lista nova chegar
  if (!queue.length) return "";
  const items = queue
    .map((i) => `<li><article class="row-card queue-item${i.error ? " refused" : ""}">
        ${queueThumb(i)}
        <div class="row-info">
          <h3>${esc(label(i))}</h3>
          <p class="sub">Guardado ${when(i.at)}${i.kind === "flight" ? ` · ${esc(flightWhen(i))}` : ""}</p>
          ${i.error ? `<p class="refused-why">${esc(i.error)}</p>` : ""}
          ${i.note ? `<p class="note">${esc(i.note)}</p>` : ""}
        </div>
        <div class="row-actions">
          ${i.error && i.kind !== "action" ? `<button type="button" class="btn btn-ghost btn-sm" data-edit="${esc(i.req)}">Corrigir</button>` : ""}
          <button type="button" class="icon-btn" data-remove="${esc(i.req)}" title="Remover"
            aria-label="Remover ${esc(label(i))}">${icon("trash", 18)}</button>
        </div>
      </article></li>`)
    .join("");
  return `<section class="queue">
      <div class="list-head"><h2>Aguardando o PC</h2><span class="slots">${queue.length}</span></div>
      <p class="note queue-note">Feitos aqui. Vão para o PC assim que ele estiver ligado, com o
        Price Monitor aberto, mesmo com este app fechado.</p>
      <ul class="rows">${items}</ul>
    </section>`;
}

const day = (iso) => (iso ? iso.split("-").reverse().join("/") : "");
function flightWhen(i) {
  return `${day(i.outbound)}${i.return_date ? ` a ${day(i.return_date)}` : " (só ida)"}`;
}

export function listScreen(snapshot, { alertsBanner, notice, queue } = {}) {
  const products = snapshot?.products || [];
  const active = products.filter((p) => p.status === "monitoring");
  const inactive = products.filter((p) => p.status !== "monitoring");
  const rows = (list) => `<ul class="rows">${list.map((p) => `<li>${productRow(p)}</li>`).join("")}</ul>`;
  const banner = alertsBanner
    ? `<section class="panel alerts-banner"><p>Receba no celular o aviso de preço baixo.</p>
       <button id="enable-alerts" class="btn btn-primary btn-sm">Ativar alertas</button></section>`
    : "";
  const lastCheck = snapshot?.last_check_at
    ? `<p class="note center">Última verificação de preços no PC: ${when(snapshot.last_check_at)}</p>`
    : "";
  let list = "";
  if (snapshot) {
    list = `<div class="list-head"><h2>Monitorando</h2><span class="slots">${active.length} ${active.length === 1 ? "produto" : "produtos"}</span></div>
      ${active.length ? rows(active) : `<div class="empty">Nenhum produto sendo monitorado no PC.</div>`}
      ${inactive.length ? `<div class="list-head"><h2>Sem monitorar</h2><span class="slots">${inactive.length}</span></div>${rows(inactive)}` : ""}`;
  }
  return `
    <header class="page-head">
      <div><h1>Produtos</h1><p>A lista do seu PC, com o menor preço de cada produto.</p></div>
      <a href="#/add" class="btn btn-primary btn-sm">${icon("plus", 16)} Adicionar</a>
    </header>
    ${notice ? `<div class="flash notice" role="status">${esc(notice)}</div>` : ""}${banner}
    ${queueSection(queue)}
    <div class="product-list products">${list}</div>${lastCheck}`;
}

// "Menor preço e média" ou "Por loja", como os botões acima do gráfico no PC. Sem lojas no
// histórico (PC antigo), não há botão e o gráfico é o do menor preço.
function chartViews(stores, view) {
  if (!stores?.length) return "";
  const button = (key, label) => `<button type="button" class="btn btn-ghost btn-sm" data-chart-view="${key}" aria-pressed="${view === key}">${label}</button>`;
  return `<div class="chart-views" role="group" aria-label="O que o gráfico mostra">${button("lowest", "Menor preço e média")}${button("stores", "Por loja")}</div>`;
}

export function productScreen(product, now = Date.now() / 1000, period = "all", view = "lowest") {
  if (!product) return `<a href="#/" class="back">← Produtos</a><div class="empty">Produto não encontrado.</div>`;
  const best = product.best;
  const alert = alertPrice(product);
  const offers = (product.offers || [])
    .map((o) => {
      const url = safeUrl(o.url);
      return `<tr>
        <td class="cell-head"><strong>${esc(o.store)}</strong></td>
        <td class="num price" data-label="Preço">${money(o.price)}</td>
        <td data-label="Diferença">${deviation(o.deviation) || "—"}</td>
        <td class="muted" data-label="Verificado">${o.checked_at ? ago(o.checked_at, now) : "—"}</td>
        <td class="end">${url ? `<a class="btn btn-ghost btn-sm" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Abrir loja ↗</a>` : ""}</td>
      </tr>`;
    })
    .join("");
  const bestUrl = safeUrl(best?.url);
  return `
    <a href="#/" class="back">← Produtos</a>
    <section class="panel hero">
      <div class="thumb thumb-lg">${safeUrl(product.image) ? `<img src="${esc(product.image)}" alt="" referrerpolicy="no-referrer">` : `<span aria-hidden="true">📦</span>`}</div>
      <div class="hero-body">
        <div class="hero-title">
          <h1>${esc(product.title)}</h1>
          ${product.status === "monitoring" || product.status === "paused"
            ? statusSwitch("product", product)
            : `<span class="tag tag-${esc(product.status)}">${esc(STATUS[product.status] || product.status)}</span>`}
        </div>
        ${product.pending ? `<p class="sub">${PENDING}</p>` : ""}
        <dl class="stats">
          <div class="stat stat-best">
            <dt class="stat-label">Menor preço</dt>
            <dd class="stat-value">${money(best?.price)}</dd>
            <dd class="stat-hint">${best ? esc(best.store) : "sem oferta ainda"} ${deviation(product.deviation)}</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Valor médio</dt>
            <dd class="stat-value">${money(product.reference)}</dd>
            <dd class="stat-hint">média dos preços achados, pagando parcelado</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Google: normalmente</dt>
            <dd class="stat-value">${product.typical ? `${money(product.typical[0])}–${money(product.typical[1])}` : "—"}</dd>
            <dd class="stat-hint">ponto de partida do valor médio</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Alerta</dt>
            <dd class="stat-value">${alert ? money(alert) : "—"}</dd>
            <dd class="stat-hint">${product.threshold ? `${pct1(product.threshold)} abaixo do valor médio` : "&nbsp;"}</dd>
          </div>
        </dl>
        ${heroActions("product", product, bestUrl ? `<a class="btn btn-primary" href="${esc(bestUrl)}" target="_blank" rel="noopener noreferrer">Abrir loja ↗</a>` : "")}
      </div>
    </section>
    <section class="panel">
      <div class="offers-head"><h2>Ofertas <span class="muted small">do menor para o maior preço, pagando parcelado</span></h2></div>
      ${offers ? `<table class="table-stack offers"><thead><tr><th>Loja</th><th>Preço</th><th>Diferença</th><th>Verificado</th><th></th></tr></thead><tbody>${offers}</tbody></table>` : `<div class="empty">Nenhuma oferta com preço ainda.</div>`}
    </section>
    <section class="panel">
      <div class="history-head">
        <h2>Histórico de preços</h2>
        <div class="seg periods" role="group" aria-label="Período">
          ${PERIODS.map((p) => `<button type="button" class="period${p.key === period ? " on" : ""}" data-period="${p.key}"
            aria-pressed="${p.key === period}">${p.label}</button>`).join("")}
        </div>
      </div>
      ${chartViews(product.chart_stores, view)}
      <div class="chart-narrow">${chartSvg(inPeriod(product.history, period, now), product.chart_store || best?.store, undefined,
        view === "stores" ? product.chart_stores : null)}</div>
    </section>`;
}

export function settingsScreen({ pairedAt, alerts, version, pcVersion }) {
  return `
    <header class="page-head"><div><h1>Ajustes</h1><p>Este celular e o PC a que ele está ligado.</p></div></header>
    <section class="panel settings">
      <dl class="device-facts">
        <div><dt>Conectado ao PC</dt><dd>${pairedAt ? `desde ${when(pairedAt)}` : "sim"}</dd></div>
        <div><dt>Alertas de preço baixo</dt><dd>${alerts ? "ligados" : "desligados"}</dd></div>
        <div><dt>Versão deste app</dt><dd>${esc(version)}</dd></div>
        <div><dt>Versão do PC</dt><dd>${pcVersion ? esc(pcVersion) : "antiga (antes da 0.4.7)"}</dd></div>
      </dl>
      ${alerts ? "" : `<button id="enable-alerts" class="btn btn-primary">Ativar alertas</button>`}
    </section>
    <section class="panel">
      <h2>Desconectar</h2>
      <p class="note">Desconectar apaga deste celular a lista e a ligação com o PC. Para usar de
        novo, leia outro QR code. No PC, remova o celular em <b>Aparelhos</b>.</p>
      <p><button id="unpair" class="btn btn-danger">Desconectar deste PC</button></p>
    </section>`;
}

// Os dias do período escolhido, contados a partir de hoje como no PC.
function inPeriod(history, period, now) {
  const since = sinceDay(period, new Date(now * 1000));
  return (history || []).filter((h) => since === null || h.d >= since);
}

// Adicionar: produto (link) ou voo, os dois com os campos das telas do PC. Com o PC desligado,
// fica guardado aqui e vai quando ele ligar.
export function addScreen({ kind = "product", url = "", title = "", needsTitle = false, busy = false, error = null, flight = {} } = {}) {
  const isFlight = kind === "flight";
  const tabs = `<div class="seg add-kind" role="tablist" aria-label="O que adicionar">
      <a role="tab" href="#/add"${isFlight ? "" : ' aria-selected="true" class="on"'}>Produto</a>
      <a role="tab" href="#/add/voo"${isFlight ? ' aria-selected="true" class="on"' : ""}>Voo</a>
    </div>`;
  const disabled = busy ? "disabled" : "";
  const errorBox = error ? `<div class="error" role="alert">${esc(error)}</div>` : "";
  const product = `
      <h2>Monitorar um produto</h2>
      <form id="add-form" class="add-form">
        <label for="add-url" class="sr-only">Link do produto</label>
        <input id="add-url" type="url" required autocomplete="off" value="${esc(url)}" ${disabled}
          placeholder="Cole o link do produto: Amazon, Mercado Livre, Magalu, Kabum…">
        ${needsTitle ? `<label class="field"><span>Nome do produto</span>
          <input id="add-title" type="text" required maxlength="500" value="${esc(title)}" ${disabled}></label>` : ""}
        ${errorBox}
        <button class="btn btn-primary" type="submit" ${disabled}>${busy ? "O PC está lendo o link…" : "Adicionar"}</button>
      </form>
      <p class="note">O seu PC lê a página, coloca na lista e procura o mesmo produto nas outras
        lojas. Com o PC desligado, o produto fica guardado aqui e vai para ele quando o Price
        Monitor abrir.</p>`;
  return `
    <header class="page-head"><div><h1>Adicionar</h1><p>Um produto pelo link, ou um voo.</p></div></header>
    ${tabs}
    <section class="panel add">${isFlight ? flightForm(flight, { busy, errorBox }) : product}</section>`;
}

const PAX = [
  ["adults", "Adultos", "12 anos ou mais", 1],
  ["children", "Crianças", "2 a 11 anos", 0],
  ["infants", "Bebês no colo", "menos de 2 anos", 0],
];

export function paxText(f) {
  const words = { adults: ["adulto", "adultos"], children: ["criança", "crianças"], infants: ["bebê", "bebês"] };
  return PAX.map(([name, , , low]) => [name, Number(f[name] ?? low)])
    .filter(([name, n]) => n || name === "adults")
    .map(([name, n]) => `${n} ${words[name][n === 1 ? 0 : 1]}`)
    .join(", ");
}

function flightForm(f, { busy, errorBox }) {
  const oneway = f.return_date === null;
  const disabled = busy ? "disabled" : "";
  const today = new Date().toISOString().slice(0, 10);
  return `
      <h2>Monitorar um voo</h2>
      <form id="flight-form" class="flight-form">
        <div class="seg" role="radiogroup" aria-label="Tipo de viagem">
          <label><input type="radio" name="trip" value="round"${oneway ? "" : " checked"}> Ida e volta</label>
          <label><input type="radio" name="trip" value="oneway"${oneway ? " checked" : ""}> Só ida</label>
        </div>
        <div class="fields">
          <div class="route-pair">
            <label class="field"><span>Origem</span>
              <input type="text" name="origin" id="origin" required autocomplete="off" value="${esc(f.origin || "")}"
                placeholder="Cidade ou aeroporto (ex.: GRU)" ${disabled}></label>
            <button type="button" class="swap" id="swap-route" title="Trocar origem e destino"
              aria-label="Trocar origem e destino">⇄</button>
            <label class="field"><span>Destino</span>
              <input type="text" name="destination" id="destination" required autocomplete="off" value="${esc(f.destination || "")}"
                placeholder="Cidade ou aeroporto" ${disabled}></label>
          </div>
          <div class="dates">
            <label class="field"><span>Ida</span>
              <input type="date" name="outbound" min="${today}" required value="${esc(f.outbound || "")}" ${disabled}></label>
            <label class="field field-return"><span>Volta</span>
              <input type="date" name="return_date" min="${today}" value="${esc(f.return_date || "")}" ${disabled}></label>
          </div>
          <div class="field">
            <span>Pessoas</span>
            <details class="pax-picker" id="pax">
              <summary class="fake-input"><span id="pax-text">${esc(paxText(f))}</span>${icon("chevron", 16)}</summary>
              <div class="popover" role="group" aria-label="Pessoas">
                ${PAX.map(([name, text, hint, low]) => `<div class="pax">
                  <div>${text}<small>${hint}</small></div>
                  <div class="stepper">
                    <button type="button" data-step="-1" data-for="${name}" aria-label="Menos ${text.toLowerCase()}">−</button>
                    <input type="number" name="${name}" id="${name}" value="${Number(f[name] ?? low)}" min="${low}" max="9" readonly aria-label="${text}">
                    <button type="button" data-step="1" data-for="${name}" aria-label="Mais ${text.toLowerCase()}">+</button>
                  </div></div>`).join("")}
                <button type="button" class="btn btn-primary btn-sm" id="pax-done">Pronto</button>
              </div>
            </details>
          </div>
        </div>
        <div class="form-foot">
          <label class="check"><input type="checkbox" name="nonstop" value="true"${f.nonstop ? " checked" : ""}> Só voo direto</label>
          <span class="cost">Ocupa <strong>11 vagas</strong> no PC</span>
          <button type="submit" class="btn btn-primary" ${disabled}>${busy ? "Enviando para o PC…" : "Monitorar voo"}</button>
        </div>
        ${errorBox}
      </form>
      <p class="note">O PC olha o Google Voos todo dia e avisa quando o preço fica bem abaixo do
        valor médio. Com o PC desligado, o voo fica guardado aqui e vai para ele quando o Price
        Monitor abrir.</p>`;
}

// ------------------------------------------------------------------ voos, lojas e lixeira

// PC de versão anterior não manda voos, lojas nem lixeira na lista.
const OLD_PC = `<div class="empty">Atualize o Price Monitor no PC para ver isto no celular.</div>`;
const LEVELS = { low: "Preço baixo", typical: "Preço normal", high: "Preço alto" };
const LEVEL_HINTS = {
  low: "abaixo do normal para estas datas",
  typical: "dentro do normal para estas datas",
  high: "acima do normal para estas datas",
};
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const flightDates = (f) => `${day(f.outbound)}${f.return_date ? ` a ${day(f.return_date)}` : ""}`;

function flightTag(f) {
  if (f.status === "ended") return `<span class="tag tag-ended">Encerrado: a data da ida passou</span>`;
  if (f.status === "purchased") return `<span class="tag tag-purchased">Comprado</span>`;
  if (f.status === "paused") return `<span class="tag tag-paused">Pausado</span>`;
  return "";
}

function flightRow(f) {
  const hint = f.summary || f.error || "ainda não checado";
  return `
    <article class="row-card${f.status === "monitoring" ? "" : " is-off"}">
      <div class="thumb thumb-plane">${icon("plane", 26)}</div>
      <div class="row-info">
        <h3><a class="stretched" href="#/v/${Number(f.id)}">${esc(f.title)}</a></h3>
        <p class="sub">${flightDates(f)} · ${esc(f.people)}${f.nonstop ? " · só direto" : ""}${
          f.status === "monitoring" && f.checked_at ? ` · verificado ${when(f.checked_at)}` : ""} ${flightTag(f)}${f.pending ? PENDING : ""}</p>
      </div>
      <div class="row-stats">
        <div class="stat stat-best">
          <span class="stat-label">Menor preço</span>
          <span class="stat-value">${f.price != null ? money(f.price) : "—"}</span>
          <span class="stat-hint">${esc(hint.length > 40 ? `${hint.slice(0, 37)}...` : hint)} ${deviation(f.deviation)}</span>
        </div>
        <div class="stat">
          <span class="stat-label">Valor médio</span>
          <span class="stat-value">${money(f.reference)}</span>
          <span class="stat-hint">${f.alert_price ? `alerta em ${money(f.alert_price)}` : "&nbsp;"}</span>
        </div>
      </div>
    </article>`;
}

export function flightsScreen(snapshot) {
  const head = `
    <header class="page-head">
      <div><h1>Voos</h1><p>Os voos que o seu PC olha no Google Voos todo dia.</p></div>
      <a href="#/add/voo" class="btn btn-primary btn-sm">${icon("plus", 16)} Adicionar voo</a>
    </header>`;
  if (!snapshot) return head;
  if (!snapshot.flights) return head + OLD_PC;
  const rows = (list) => `<ul class="rows">${list.map((f) => `<li>${flightRow(f)}</li>`).join("")}</ul>`;
  const active = snapshot.flights.filter((f) => f.status === "monitoring");
  const inactive = snapshot.flights.filter((f) => f.status === "paused" || f.status === "purchased");
  const ended = snapshot.flights.filter((f) => f.status === "ended");
  return `${head}
    <div class="list-head"><h2>Monitorando</h2><span class="slots">${plural(active.length, "voo", "voos")}</span></div>
    ${active.length ? rows(active) : `<div class="empty">Nenhum voo sendo monitorado no PC.</div>`}
    ${inactive.length ? `<div class="list-head"><h2>Sem monitorar</h2><span class="slots">não gastam vaga</span></div>${rows(inactive)}` : ""}
    ${ended.length ? `<div class="list-head"><h2>Encerrados</h2><span class="slots">não gastam vaga</span></div>${rows(ended)}` : ""}`;
}

export function flightScreen(f, now = Date.now() / 1000, period = "all", view = "lowest") {
  if (!f) return `<a href="#/voos" class="back">← Voos</a><div class="empty">Voo não encontrado.</div>`;
  const url = safeUrl(f.url);
  const google = url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">abrir no Google Voos ↗</a>` : "";
  const stops = (n) => (n === 0 ? "direto" : plural(Number(n), "parada", "paradas"));
  const options = (f.options || [])
    // sem a lista de lojas do Google, quem vende cada voo é a própria companhia, como no PC
    .map((o, i) => `<tr${i === 0 ? ' class="best-row"' : ""}>
        <td class="cell-head"><strong>${esc(o.airline)}</strong></td>
        <td data-label="Companhia"><span class="airline"><strong>${esc(o.airline)}</strong><small>${esc(o.numbers || "")}</small></span></td>
        <td data-label="Ida"><span class="legs"><span>${esc(o.departure || "")} → ${esc(o.arrival || "")}</span>
          <span class="muted">${esc(o.route || "")} · ${esc(o.duration || "")} · ${stops(o.stops)}</span></span></td>
        <td class="num price" data-label="Preço">${money(o.price)}</td>
        <td data-label="Diferença">${deviation(o.deviation) || "—"}</td>
      </tr>`)
    .join("");
  const level = LEVELS[f.level];
  const best = (f.options || [])[0];
  const sellers = best?.sellers || [];
  return `
    <a href="#/voos" class="back">← Voos</a>
    <section class="panel hero">
      <div class="thumb thumb-lg thumb-plane">${icon("plane", 44)}</div>
      <div class="hero-body">
        <div class="hero-title">
          <h1>${esc(f.title)}</h1>
          ${f.status === "monitoring" || f.status === "paused" ? statusSwitch("flight", f) : flightTag(f)}
        </div>
        <p class="sub">
          <span>Ida ${day(f.outbound)}${f.return_date ? ` · volta ${day(f.return_date)}` : " · só ida"}</span>
          <span>${esc(f.people)}</span>
          <span class="muted">${esc(f.route || "")}</span>
          ${f.nonstop ? `<span class="tag tag-direct">só direto</span>` : ""}
          ${google}
          ${f.pending ? PENDING : ""}
        </p>
        <dl class="stats">
          <div class="stat stat-best">
            <dt class="stat-label">Menor preço</dt>
            <dd class="stat-value">${f.price != null ? money(f.price) : "Ainda sem preço"}</dd>
            <dd class="stat-hint">${f.summary ? `${esc(f.summary)} ${deviation(f.deviation)}` : esc(f.error || "a 1ª checagem ainda não rodou")}</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Valor médio</dt>
            <dd class="stat-value">${money(f.reference)}</dd>
            <dd class="stat-hint">média dos menores preços de cada dia</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Google: normalmente</dt>
            <dd class="stat-value">${f.typical ? `${money(f.typical[0])}–${money(f.typical[1])}` : "—"}</dd>
            <dd class="stat-hint">ponto de partida do valor médio</dd>
          </div>
          <div class="stat">
            <dt class="stat-label">Alerta</dt>
            <dd class="stat-value">${f.alert_price ? money(f.alert_price) : "—"}</dd>
            <dd class="stat-hint">${f.threshold ? `${pct1(f.threshold)} abaixo do valor médio` : "&nbsp;"}</dd>
          </div>
        </dl>
        ${f.price != null && f.error ? `<p class="note warn">Última checagem: ${esc(f.error)}</p>` : ""}
        <p class="note">Preço total da viagem para ${esc(f.people)}${f.return_date ? ", ida e volta" : ""}, como o
          Google Voos mostra. Checado 1 vez por dia pelo PC.</p>
        ${heroActions("flight", f)}
      </div>
    </section>
    ${sellers.length ? storesToday(f, best, sellers, now, stops) : `<section class="panel">
      <div class="offers-head"><h2>Lojas de hoje <span class="muted small">do menor para o maior preço${
        f.checked_at ? `, checado ${ago(f.checked_at, now)}` : ""}</span></h2></div>
      ${options ? `<table class="table-stack flight-options"><thead><tr><th>Loja</th><th>Companhia</th><th>Ida</th><th class="num">Preço</th><th>Diferença</th></tr></thead><tbody>${options}</tbody></table>` : `<div class="empty">Ainda sem preço: o voo é checado logo depois de salvo e depois uma vez por dia.</div>`}
    </section>`}
    <section class="panel">
      <div class="history-head">
        <h2>Histórico de preços</h2>
        <div class="seg periods" role="group" aria-label="Período">
          ${PERIODS.map((p) => `<button type="button" class="period${p.key === period ? " on" : ""}" data-period="${p.key}"
            aria-pressed="${p.key === period}">${p.label}</button>`).join("")}
        </div>
      </div>
      ${flightHistoryStats(f, level)}
      ${chartViews(f.chart_stores, view)}
      <div class="chart-narrow">${chartSvg(inPeriod(f.history, period, now), "Menor preço do dia", FLIGHT_CHART,
        view === "stores" ? f.chart_stores : null)}</div>
    </section>`;
}

// As lojas que vendem o voo mais barato, cada uma com a companhia do voo, como no PC.
function storesToday(f, best, sellers, now, stops) {
  const back = best.returning;
  const rows = sellers
    .map((s, i) => `<tr${i === 0 ? ' class="best-row"' : ""}>
        <td class="cell-head"><strong>${/^https:\/\//.test(s.url || "")
          ? `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.name)} ↗</a>`
          : esc(s.name)}</strong>${s.airline ? ' <span class="tag">companhia aérea</span>' : ""}${
          s.separate ? ' <small class="muted">ida e volta separadas</small>' : ""}</td>
        <td data-label="Companhia">${esc(best.airline)}</td>
        <td class="num price" data-label="Preço">${money(s.price)}</td>
        <td data-label="Diferença">${deviation(s.deviation) || "—"}</td>
      </tr>`)
    .join("");
  return `<section class="panel">
      <div class="offers-head"><h2>Lojas de hoje <span class="muted small">do menor para o maior preço${
        f.checked_at ? `, checado ${ago(f.checked_at, now)}` : ""}</span></h2></div>
      <p class="flight-legs">
        <span class="airline"><strong>${esc(best.airline)}</strong><small>${esc(best.numbers || "")}</small></span>
        <span class="legs"><span>Ida ${esc(best.departure || "")} → ${esc(best.arrival || "")}</span>
          <span class="muted">${esc(best.route || "")} · ${esc(best.duration || "")} · ${stops(best.stops)}</span></span>
        ${back ? `<span class="legs"><span>Volta ${esc(back.departure || "")} → ${esc(back.arrival || "")}</span>
          <span class="muted">${esc(back.numbers || "")}${back.route ? ` · ${esc(back.route)}` : ""}</span></span>` : ""}
      </p>
      <table class="table-stack sellers"><thead><tr><th>Loja</th><th>Companhia</th><th class="num">Preço</th><th>Diferença</th></tr></thead><tbody>${rows}</tbody></table>
      <p class="note">Lojas do Google Voos e da MaxMilhas para este voo, com o preço total para todas as pessoas.
        O menor preço e o alerta usam a loja mais barata.</p>
    </section>`;
}

const FLIGHT_CHART = {
  bestHint: "",
  note: "Um ponto por dia, preço total da viagem.",
  label: "Gráfico do menor preço de cada dia e do valor médio",
};

// Menor e maior preço já vistos e o que o Google diz hoje, como no histórico do voo no PC.
function flightHistoryStats(f, level) {
  const days = (f.history || []).filter((h) => h.best != null);
  const pick = (better) => days.reduce((a, b) => (a && better(Number(a.best), Number(b.best)) ? a : b), null);
  const lowest = pick((a, b) => a <= b);
  const highest = pick((a, b) => a >= b);
  const stat = (title, value, hint) => `<div class="stat"><dt class="stat-label">${title}</dt>
      <dd class="stat-value">${value}</dd><dd class="stat-hint">${hint || "&nbsp;"}</dd></div>`;
  return `<dl class="stats stats-3">
      ${stat("Menor preço já visto", lowest ? money(lowest.best) : "—", lowest && day(lowest.d))}
      ${stat("Maior preço já visto", highest ? money(highest.best) : "—", highest && day(highest.d))}
      ${stat("Google diz hoje", level || "—", LEVEL_HINTS[f.level])}
    </dl>`;
}

function storeTile(s) {
  return `<li><article class="store${s.enabled ? "" : " store-blocked"}">
      <span class="avatar" data-hue="${(Number(s.id) * 47) % 360}" aria-hidden="true">${esc((s.name || "?").slice(0, 1).toUpperCase())}</span>
      <div class="store-info"><h3>${esc(s.name)}</h3><p>${esc(s.domain)}${s.pending ? ` ${PENDING}` : ""}</p></div>
      ${s.enabled
        ? `<button type="button" class="btn btn-ghost btn-sm" data-act="block" ${actOn("store", s)}
            data-confirm="Ela some de todos os produtos, deixa de ser consultada e sai do valor médio.">Bloquear</button>`
        : `<button type="button" class="btn btn-ghost btn-sm" data-act="unblock" ${actOn("store", s)}>Desbloquear</button>`}
    </article></li>`;
}

export function storesScreen(snapshot) {
  const head = `
    <header class="page-head"><div><h1>Lojas</h1>
      <p>Lojas bloqueadas não são consultadas, não aparecem nos produtos e não entram no valor
        médio. O bloqueio vale para todos os produtos.</p></div></header>`;
  if (!snapshot) return head;
  if (!snapshot.stores) return head + OLD_PC;
  const blocked = snapshot.stores.filter((s) => !s.enabled);
  const allowed = snapshot.stores.filter((s) => s.enabled);
  const grid = (list, none) =>
    list.length ? `<ul class="store-grid">${list.map(storeTile).join("")}</ul>` : `<div class="empty">${none}</div>`;
  return `${head}
    <div class="list-head"><h2>Bloqueadas</h2><span class="count">${blocked.length}</span></div>
    ${grid(blocked, "Nenhuma loja bloqueada.")}
    <div class="list-head"><h2>Liberadas</h2><span class="count">${allowed.length}</span></div>
    ${grid(allowed, "Nenhuma loja liberada.")}`;
}

// Dias até a lixeira apagar de vez, contados como no PC (dias inteiros desde que entrou).
const daysLeft = (trashedAt, days, now) => Math.max(0, days - Math.floor((now - trashedAt) / 86400));

function trashRow({ target, item, thumb, sub, left }) {
  return `<li><article class="row-card row-trash is-off">
      ${thumb}
      <div class="row-info"><h3>${esc(item.title)}</h3><p class="sub">${sub}${item.pending ? ` ${PENDING}` : ""}</p></div>
      <div class="row-stats"><div class="stat">
        <span class="stat-label">Apaga em</span>
        <span class="stat-value">${plural(left, "dia", "dias")}</span>
      </div></div>
      <div class="row-actions">
        <button type="button" class="btn btn-ghost" data-act="restore" ${actOn(target, item)}>Restaurar</button>
      </div>
    </article></li>`;
}

export function trashScreen(snapshot, now = Date.now() / 1000) {
  const days = snapshot?.trash?.days || 30;
  const head = `
    <header class="page-head"><div><h1>Lixeira</h1>
      <p>Produtos e voos aqui não são monitorados e são apagados de vez depois de ${days} dias.</p></div></header>`;
  if (!snapshot) return head;
  if (!snapshot.trash) return head + OLD_PC;
  const { products = [], flights = [] } = snapshot.trash;
  if (!products.length && !flights.length) return `${head}<div class="empty">A lixeira está vazia.</div>`;
  const rows = [
    ...products.map((p) => trashRow({
      target: "product",
      item: p,
      thumb: `<div class="thumb">${safeUrl(p.image) ? `<img src="${esc(p.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span aria-hidden="true">📦</span>`}</div>`,
      sub: `Na lixeira desde ${when(p.trashed_at)}`,
      left: daysLeft(p.trashed_at, days, now),
    })),
    ...flights.map((f) => trashRow({
      target: "flight",
      item: f,
      thumb: `<div class="thumb thumb-plane">${icon("plane", 26)}</div>`,
      sub: `Voo · na lixeira desde ${when(f.trashed_at)}`,
      left: daysLeft(f.trashed_at, days, now),
    })),
  ];
  return `${head}<ul class="rows">${rows.join("")}</ul>`;
}
