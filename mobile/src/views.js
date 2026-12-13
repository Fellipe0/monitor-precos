// Telas do app do celular. HTML montado aqui, sempre com o texto escapado (nomes de produto e
// de loja vêm de páginas de terceiros).

import { chartSvg, PERIODS, sinceDay } from "./chart.js";
import { ago, money, pct, when } from "./format.js";

import { esc } from "./esc.js";
import { label } from "./queue.js";

export { esc };

// Só links http(s) viram botão: nada de javascript: vindo de uma página de loja.
const safeUrl = (url) => (/^https?:\/\//i.test(url || "") ? url : null);

const STATUS = { monitoring: "Monitorando", paused: "Pausado", purchased: "Comprado" };

function badge(deviation) {
  if (deviation == null) return "";
  const n = Number(deviation);
  const tone = n <= -1 ? "down" : n >= 1 ? "up" : "flat";
  return `<span class="badge ${tone}">${pct(deviation)}</span>`;
}

export function statusBar(s) {
  return `<div class="status ${s.tone}" role="status">${esc(s.text)}</div>`;
}

export function pairingScreen({ standalone, ios, error, linkWaiting }) {
  const installHint =
    ios && !standalone
      ? `<div class="card hint"><b>Instale primeiro.</b> Toque em Compartilhar
         <span aria-hidden="true">⎙</span> e em <b>Adicionar à Tela de Início</b>. Depois abra o
         Price Monitor pelo ícone e leia o QR code de lá: no iPhone, os alertas só funcionam assim.
         ${linkWaiting ? "O QR code que você leu continua valendo por alguns minutos: use o mesmo." : ""}</div>`
      : "";
  return `
    <section class="pair">
      <h1>Ver os preços no celular</h1>
      ${installHint}
      <ol class="steps">
        <li>No PC, abra o Price Monitor, vá em <b>Aparelhos</b> e clique em <b>Adicionar aparelho</b>.</li>
        <li>Toque em <b>Ler QR code</b> e aponte para o código da tela do PC.</li>
      </ol>
      ${error ? `<p class="error" role="alert">${esc(error)}</p>` : ""}
      <button id="scan" class="btn primary">Ler QR code</button>
      <div id="scanner" class="scanner" hidden>
        <video id="video" playsinline muted></video>
        <button id="scan-cancel" class="btn">Cancelar</button>
      </div>
      <details class="paste">
        <summary>Não consegue ler? Cole o link</summary>
        <textarea id="link" rows="3" placeholder="https://…#p=…"></textarea>
        <button id="paste" class="btn">Conectar com o link</button>
      </details>
    </section>`;
}

// Cadastros feitos no celular que o PC ainda não recebeu (ou recusou).
function queueSection(queue) {
  if (!queue?.length) return "";
  const items = queue
    .map((i) => `
      <li class="${i.error ? "refused" : ""}">
        <span class="info">
          <span class="title">${esc(label(i))}</span>
          <span class="muted small">Guardado ${when(i.at)}</span>
          ${i.error ? `<span class="error small">${esc(i.error)}</span>` : ""}
          ${i.note ? `<span class="muted small">${esc(i.note)}</span>` : ""}
        </span>
        <span class="actions">
          ${i.error ? `<button type="button" class="btn small" data-edit="${esc(i.req)}">Corrigir</button>` : ""}
          <button type="button" class="btn small" data-remove="${esc(i.req)}">Remover</button>
        </span>
      </li>`)
    .join("");
  return `<section class="card queue">
      <h2>Aguardando o PC</h2>
      <p class="muted small">Cadastrados aqui. Vão para o PC assim que ele estiver ligado, com o
        Price Monitor aberto, mesmo com este app fechado.</p>
      <ul>${items}</ul>
    </section>`;
}

export function listScreen(snapshot, { alertsBanner, notice, queue } = {}) {
  const products = snapshot?.products || [];
  const items = products
    .map((p) => {
      const best = p.best;
      return `
      <li><a class="product" href="#/p/${Number(p.id)}">
        ${safeUrl(p.image) ? `<img src="${esc(p.image)}" alt="" loading="lazy">` : `<span class="noimg"></span>`}
        <span class="info">
          <span class="title">${esc(p.title)}</span>
          <span class="price"><b>${money(best?.price)}</b> ${best ? `<span class="muted">${esc(best.store)}</span>` : ""} ${badge(p.deviation)}</span>
          <span class="muted small">Valor médio ${money(p.reference)}${p.status !== "monitoring" ? ` · ${esc(STATUS[p.status] || p.status)}` : ""}</span>
        </span>
      </a></li>`;
    })
    .join("");
  const banner = alertsBanner
    ? `<div class="card alerts-banner"><p>Receba no celular o aviso de preço baixo.</p>
       <button id="enable-alerts" class="btn primary">Ativar alertas</button></div>`
    : "";
  const lastCheck = snapshot?.last_check_at
    ? `<p class="muted small center">Última verificação de preços no PC: ${when(snapshot.last_check_at)}</p>`
    : "";
  const empty = snapshot && !products.length ? `<p class="muted center">Nenhum produto no PC ainda.</p>` : "";
  const add = `<a href="#/add" class="btn add-btn">+ Adicionar produto</a>`;
  return `${notice ? `<p class="card notice" role="status">${esc(notice)}</p>` : ""}${banner}${add}
    ${queueSection(queue)}
    <ul class="products">${items}</ul>${empty}${lastCheck}
    <p class="center"><a href="#/settings" class="muted small">Configurações</a></p>`;
}

export function productScreen(product, now = Date.now() / 1000, period = "all") {
  if (!product) return `<p class="muted center">Produto não encontrado.</p><p class="center"><a href="#/">Voltar</a></p>`;
  const best = product.best;
  const trigger =
    product.reference && product.threshold
      ? money((Number(product.reference) * (1 - Number(product.threshold) / 100)).toFixed(2))
      : null;
  const offers = (product.offers || [])
    .map((o) => {
      const url = safeUrl(o.url);
      return `<li>
        <span class="store">${esc(o.store)}</span>
        <span class="price"><b>${money(o.price)}</b> ${badge(o.deviation)}</span>
        <span class="muted small">${o.checked_at ? `verificado ${ago(o.checked_at, now)}` : ""}</span>
        ${url ? `<a class="btn small" href="${esc(url)}" target="_blank" rel="noopener">Abrir</a>` : ""}
      </li>`;
    })
    .join("");
  const bestUrl = safeUrl(best?.url);
  return `
    <a href="#/" class="back">‹ Produtos</a>
    <article class="detail">
      ${safeUrl(product.image) ? `<img class="hero" src="${esc(product.image)}" alt="">` : ""}
      <h1>${esc(product.title)}</h1>
      <p class="big"><b>${money(best?.price)}</b> ${best ? `na ${esc(best.store)}` : ""} ${badge(product.deviation)}</p>
      ${bestUrl ? `<a class="btn primary" href="${esc(bestUrl)}" target="_blank" rel="noopener">Abrir loja</a>` : ""}
      <dl class="facts">
        <div><dt>Valor médio</dt><dd>${money(product.reference)}</dd></div>
        ${product.typical ? `<div><dt>Faixa do Google</dt><dd>${money(product.typical[0])} a ${money(product.typical[1])}</dd></div>` : ""}
        ${trigger ? `<div><dt>Alerta abaixo de</dt><dd>${trigger}</dd></div>` : ""}
        <div><dt>Situação</dt><dd>${esc(STATUS[product.status] || product.status)}</dd></div>
      </dl>
      <h2>Lojas</h2>
      ${offers ? `<ul class="offers">${offers}</ul>` : `<p class="muted">Nenhuma oferta com preço ainda.</p>`}
      <div class="history-head">
        <h2>Histórico de preços</h2>
        <div class="periods" role="group" aria-label="Período">
          ${PERIODS.map((p) => `<button type="button" class="period${p.key === period ? " on" : ""}" data-period="${p.key}"
            aria-pressed="${p.key === period}">${p.label}</button>`).join("")}
        </div>
      </div>
      ${chartSvg(inPeriod(product.history, period, now), product.chart_store || best?.store)}
    </article>`;
}

export function settingsScreen({ pairedAt, alerts, version }) {
  return `
    <a href="#/" class="back">‹ Produtos</a>
    <section class="settings">
      <h1>Configurações</h1>
      <p>Conectado ao PC ${pairedAt ? `desde ${when(pairedAt)}` : ""}.</p>
      <p>Alertas de preço baixo: <b>${alerts ? "ligados" : "desligados"}</b></p>
      ${alerts ? "" : `<button id="enable-alerts" class="btn">Ativar alertas</button>`}
      <hr>
      <p class="muted small">Desconectar apaga deste celular a lista e a ligação com o PC. Para usar de
        novo, leia outro QR code. No PC, remova o celular em <b>Aparelhos</b>.</p>
      <button id="unpair" class="btn danger">Desconectar deste PC</button>
      <p class="muted small">Versão ${esc(version)}</p>
    </section>`;
}

// Os dias do período escolhido, contados a partir de hoje como no PC.
function inPeriod(history, period, now) {
  const since = sinceDay(period, new Date(now * 1000));
  return (history || []).filter((h) => since === null || h.d >= since);
}

// Adicionar produto: o link vai para o PC, que lê a página e passa a monitorar.
export function addScreen({ url = "", title = "", needsTitle = false, busy = false, error = null } = {}) {
  return `
    <a href="#/" class="back">‹ Produtos</a>
    <section class="add">
      <h1>Adicionar produto</h1>
      <p class="muted">Cole o link do produto. O seu PC lê a página, coloca na lista e começa a
        buscar o mesmo produto nas outras lojas. Com o PC desligado, o produto fica guardado aqui
        e vai para ele quando o Price Monitor abrir.</p>
      <form id="add-form">
        <label for="add-url">Link do produto</label>
        <textarea id="add-url" rows="3" required placeholder="https://…" ${busy ? "disabled" : ""}>${esc(url)}</textarea>
        ${needsTitle ? `<label for="add-title">Nome do produto</label>
          <input id="add-title" type="text" required maxlength="500" value="${esc(title)}" ${busy ? "disabled" : ""}>` : ""}
        ${error ? `<p class="error" role="alert">${esc(error)}</p>` : ""}
        <button class="btn primary" type="submit" ${busy ? "disabled" : ""}>${busy ? "O PC está lendo o link…" : "Adicionar"}</button>
      </form>
    </section>`;
}
