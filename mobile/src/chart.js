// Gráfico do histórico, igual ao da página do produto no PC (app/services/history.py, desenho
// "narrow"): o menor preço de cada dia e o valor médio; no "Por loja", a média e cada loja.
// Mesmo eixo de R$, mesmas linhas de grade, datas, valores na ponta e cores.
// tests/fixtures/mobile/chart.json guarda o que o PC desenha; test/chart.test.js compara.

import { esc } from "./esc.js";

export const PERIODS = [
  { key: "7", label: "7 dias", days: 7 },
  { key: "30", label: "30 dias", days: 30 },
  { key: "all", label: "Tudo", days: null },
];

const WIDTH = 320;
const HEIGHT = 220;
const LEFT = 62;
const RIGHT = 88;
const TOP = 16;
const BOTTOM = 30;

// Primeiro dia do período (UTC, como o PC), ou null para tudo.
export function sinceDay(period, now = new Date()) {
  const days = PERIODS.find((p) => p.key === period)?.days;
  if (!days) return null;
  const day = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - (days - 1)));
  return day.toISOString().slice(0, 10);
}

// "R$ 1.234,56", como app/money.py (e sem o ",00" no eixo e nas pontas).
export function brl(value) {
  if (value == null) return "—";
  const [int, cents] = Number(value).toFixed(2).split(".");
  return `R$ ${int.replace(/\B(?=(\d{3})+(?!\d))/g, ".")},${cents}`;
}
const shortBrl = (value) => brl(value).replace(/,00$/, "");

// Arredonda como o Python (round(x, 1) e f"{x:.1f}") para sair o mesmo desenho do PC.
const round1 = (v) => Number(v.toFixed(1));
const fixed1 = (v) => v.toFixed(1);

// Contas em centavos inteiros onde o PC usa Decimal: sem erro de ponto flutuante no eixo.
const toCents = (value) => Math.round(Number(value) * 100);

function niceStep(span) {
  const raw = Math.max(span / 3, 0.01);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  for (const factor of [1, 2, 2.5, 5, 10]) {
    if (raw <= factor * magnitude) return Math.round(factor * magnitude * 100);
  }
  return Math.round(10 * magnitude * 100);
}

const dayLabel = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;
const dateLabel = (iso) => `${dayLabel(iso)}/${iso.slice(0, 4)}`;

// stores (nomes, na ordem do PC) liga o "Por loja": a média e uma linha por loja (d.s[i] em
// cada dia), sem a linha do menor preço; o rótulo do fim fica na média e na 1ª loja, como no PC.
export function chartData(history, storeName, stores = null) {
  const days = history || [];
  if (!days.length) return null;
  const avg = { key: "avg", name: "Valor médio", values: days.map((d) => d.avg ?? null) };
  const series = stores?.length
    ? [avg, ...stores.map((name, i) => ({ key: `s${i + 1}`, name, values: days.map((d) => d.s?.[i] ?? null) }))]
    : [{ key: "best", name: storeName || "Loja mais barata", values: days.map((d) => d.best ?? null) }, avg];
  const labeled = stores?.length ? ["avg", "s1"] : ["best", "avg"];
  const cents = series.flatMap((s) => s.values).filter((v) => v != null).map(toCents);
  if (!cents.length) return null;
  let low = Math.min(...cents);
  let high = Math.max(...cents);
  if (low === high) {
    low *= 0.95;
    high *= 1.05;
  }
  const step = niceStep((high - low) / 100);
  const bottom = Math.floor(low / step) * step;
  const top = Math.ceil(high / step) * step;
  const plotW = WIDTH - LEFT - RIGHT;
  const plotH = HEIGHT - TOP - BOTTOM;
  const n = days.length;
  const xs = days.map((_, i) => LEFT + (n > 1 ? (i * plotW) / (n - 1) : plotW / 2));
  const y = (valueCents) => round1(TOP + ((top - valueCents) / (top - bottom)) * plotH);

  for (const s of series) {
    const parts = [];
    let penDown = false;
    let end = null;
    s.values.forEach((value, i) => {
      if (value == null) {
        penDown = false;
        return;
      }
      const vy = y(toCents(value));
      parts.push(`${penDown ? "L" : "M"}${fixed1(xs[i])},${fixed1(vy)}`);
      penDown = true;
      end = { x: round1(xs[i]), y: vy, label: shortBrl(value) };
    });
    if (end && !labeled.includes(s.key)) end.label = null;
    s.path = parts.join(" ");
    s.end = end;
  }
  const ends = series.map((s) => s.end).filter((e) => e && e.label);
  if (ends.length === 2 && Math.abs(ends[0].y - ends[1].y) < 14) {
    const [upper, lower] = [...ends].sort((a, b) => a.y - b.y);
    upper.label_y = upper.y - 7;
    lower.label_y = lower.y + 7;
  }
  for (const e of ends) if (e.label_y === undefined) e.label_y = e.y;

  const ticks = [];
  for (let value = bottom; value <= top; value += step) {
    ticks.push({ y: y(value), label: shortBrl(value / 100) });
  }
  const labelAt = [...new Set([0, Math.floor(n / 2), n - 1])].sort((a, b) => a - b);
  return {
    width: WIDTH,
    height: HEIGHT,
    left: LEFT,
    right: WIDTH - RIGHT,
    top: TOP,
    bottom: HEIGHT - BOTTOM,
    series,
    ticks,
    x_labels: labelAt.map((i) => ({ x: round1(xs[i]), label: dayLabel(days[i].d) })),
    points: days.map((d, i) => ({
      x: round1(xs[i]),
      date: dateLabel(d.d),
      rows: series.map((s) => ({
        key: s.key,
        name: s.name,
        value: brl(s.values[i]),
        y: s.values[i] == null ? null : y(toCents(s.values[i])),
      })),
    })),
  };
}

// Os textos são os do produto; o voo passa os dele (app/web/templates/flight.html).
const PRODUCT_TEXT = {
  bestHint: "",
  note: "Um ponto por dia, pagando parcelado.",
  label: "Gráfico do menor preço de cada dia e do valor médio",
};

export function chartSvg(history, storeName, text = PRODUCT_TEXT, stores = null) {
  const c = chartData(history, storeName, stores);
  if (!c) return `<p class="muted">Ainda não há histórico para o gráfico.</p>`;
  const legend = c.series
    .map(
      (s) => `<span class="legend-item"><span class="key key-${s.key}" aria-hidden="true"></span>
        ${esc(s.name)}${s.key === "best" && text.bestHint ? ` <span class="muted">(${esc(text.bestHint)})</span>` : ""}</span>`,
    )
    .join("");
  const ticks = c.ticks
    .map(
      (t) => `<line class="grid" x1="${c.left}" x2="${c.right}" y1="${t.y}" y2="${t.y}"/>
      <text class="tick" x="${c.left - 8}" y="${t.y + 4}" text-anchor="end">${esc(t.label)}</text>`,
    )
    .join("");
  const xLabels = c.x_labels
    .map((l) => `<text class="tick" x="${l.x}" y="${c.bottom + 20}" text-anchor="middle">${l.label}</text>`)
    .join("");
  const lines = c.series
    .map(
      (s) => `<path class="line line-${s.key}" d="${s.path}"/>${
        s.end
          ? `<circle class="dot dot-${s.key}" cx="${s.end.x}" cy="${s.end.y}" r="4"/>${
              s.end.label
                ? `<text class="end-label" x="${s.end.x + 10}" y="${s.end.label_y + 4}">${esc(s.end.label)}</text>`
                : ""
            }`
          : ""
      }`,
    )
    .join("");
  const hover = c.series.map((s) => `<circle class="dot dot-${s.key} hover-${s.key}" r="4" hidden/>`).join("");
  return `
    <figure class="chart" data-chart data-points="${esc(JSON.stringify(c.points))}">
      <figcaption class="legend">${legend}
        <span class="muted small">${esc(text.note)}</span></figcaption>
      <div class="chart-wrap">
        <svg viewBox="0 0 ${c.width} ${c.height}" role="img"
             aria-label="${esc(stores?.length ? "Gráfico do preço de cada loja e do valor médio" : text.label || `Gráfico do valor médio e do preço da ${storeName || "loja mais barata"} por dia`)}">
          ${ticks}${xLabels}
          <line class="crosshair" x1="0" x2="0" y1="${c.top}" y2="${c.bottom}" hidden/>
          ${lines}${hover}
          <rect class="hit" x="${c.left}" y="${c.top}" width="${c.right - c.left}" height="${c.bottom - c.top}"/>
        </svg>
        <div class="chart-tip" role="status" hidden></div>
      </div>
    </figure>`;
}

// Toque ou mouse no gráfico: linha no dia mais perto e a caixinha com a data e os dois valores,
// como no PC. Chamado pelo app depois de desenhar a tela.
export function wireChart(fig) {
  const svg = fig.querySelector("svg");
  const tip = fig.querySelector(".chart-tip");
  const hair = svg.querySelector(".crosshair");
  const points = JSON.parse(fig.dataset.points);
  const width = svg.viewBox.baseVal.width;

  function show(i) {
    const p = points[i];
    hair.setAttribute("x1", p.x);
    hair.setAttribute("x2", p.x);
    hair.removeAttribute("hidden");
    const date = document.createElement("div");
    date.className = "tip-date";
    date.textContent = p.date;
    tip.replaceChildren(date);
    for (const r of p.rows) {
      const row = document.createElement("div");
      row.className = "tip-row";
      const key = document.createElement("span");
      key.className = "key key-" + r.key;
      const value = document.createElement("strong");
      value.textContent = r.value;
      const name = document.createElement("span");
      name.textContent = r.name;
      row.append(key, value, name);
      tip.append(row);
      const dot = svg.querySelector(".hover-" + r.key);
      if (r.y === null) dot.setAttribute("hidden", "");
      else {
        dot.setAttribute("cx", p.x);
        dot.setAttribute("cy", r.y);
        dot.removeAttribute("hidden");
      }
    }
    tip.hidden = false;
    const box = svg.getBoundingClientRect();
    const x = (p.x * box.width) / width;
    const right = x + 14 + tip.offsetWidth <= box.width;
    tip.style.left = Math.max(0, right ? x + 14 : x - 14 - tip.offsetWidth) + "px";
  }

  function nearest(event) {
    const box = svg.getBoundingClientRect();
    const x = ((event.clientX - box.left) * width) / box.width;
    let best = 0;
    points.forEach((p, i) => {
      if (Math.abs(p.x - x) < Math.abs(points[best].x - x)) best = i;
    });
    return best;
  }

  svg.addEventListener("pointermove", (e) => show(nearest(e)));
  svg.addEventListener("pointerdown", (e) => show(nearest(e)));
}
