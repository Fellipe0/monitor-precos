// Telas do app do celular. HTML montado aqui, sempre com o texto escapado (nomes de produto e
// de loja vêm de páginas de terceiros).

import { ago, money, pct, when } from "./format.js";

export const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );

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

export function pairingScreen({ standalone, ios, error }) {
  const installHint =
    ios && !standalone
      ? `<div class="card hint"><b>Instale primeiro.</b> Toque em Compartilhar
         <span aria-hidden="true">⎙</span> e em <b>Adicionar à Tela de Início</b>. Depois abra o
         Price Monitor pelo ícone e leia o QR code de lá: no iPhone, os alertas só funcionam assim.</div>`
      : "";
  return `
    <section class="pair">
      <h1>Ver os preços no celular</h1>
      ${installHint}
      <ol class="steps">
        <li>No PC, abra o Price Monitor, vá em <b>Celular</b> e clique em <b>Conectar celular</b>.</li>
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

export function listScreen(snapshot, { alertsBanner }) {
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
  return `${banner}<ul class="products">${items}</ul>${empty}${lastCheck}
    <p class="center"><a href="#/settings" class="muted small">Configurações</a></p>`;
}

export function productScreen(product, now = Date.now() / 1000) {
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
      <h2>Histórico (30 dias)</h2>
      ${chart(product.history || [])}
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
        novo, leia outro QR code. No PC, remova o celular em <b>Celular</b>.</p>
      <button id="unpair" class="btn danger">Desconectar deste PC</button>
      <p class="muted small">Versão ${esc(version)}</p>
    </section>`;
}

// Gráfico do histórico: valor médio e loja mais barata de cada dia, no mesmo eixo de R$.
export function chart(history, width = 340, height = 160) {
  const points = history.filter((h) => h.avg != null || h.low != null);
  if (points.length < 2) return `<p class="muted">Ainda não há dias suficientes para o gráfico.</p>`;
  const values = points.flatMap((h) => [h.avg, h.low]).filter((v) => v != null).map(Number);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const pad = 6;
  const x = (i) => pad + (i * (width - 2 * pad)) / (points.length - 1);
  const y = (v) => height - pad - ((Number(v) - min) * (height - 2 * pad)) / span;
  const line = (key) =>
    points
      .map((h, i) => (h[key] == null ? null : `${x(i).toFixed(1)},${y(h[key]).toFixed(1)}`))
      .filter(Boolean)
      .join(" ");
  return `
    <figure class="chart">
      <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Histórico de preços">
        <polyline class="avg" points="${line("avg")}" fill="none"/>
        <polyline class="low" points="${line("low")}" fill="none"/>
      </svg>
      <figcaption><span class="key avg"></span>Valor médio <span class="key low"></span>Mais barato do dia
        <span class="muted small">${money(min)} a ${money(max)}</span></figcaption>
    </figure>`;
}
