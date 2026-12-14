// Fila do que foi feito no celular esperando o PC: cadastros (produto e voo) e ações (pausar,
// comprado, lixeira, restaurar, alerta, bloquear loja).
// Regras puras: quem guarda é o Store e quem manda é o Sync (sync.js). O PC responde cada
// pedido pelo "req" e cadastra uma vez só, mesmo recebendo o mesmo pedido de novo.

function randomReq() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(12));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const sameUrl = (a, b) => (a || "").trim() === (b || "").trim();

// Um cadastro novo: { kind: "product", url, title } ou { kind: "flight", … }.
export function newItem(fields, now = Date.now() / 1000) {
  const item = { ...fields, req: randomReq(), at: now };
  if (typeof item.url === "string") item.url = item.url.trim();
  return item;
}

// O que faz dois cadastros serem o mesmo: o link do produto; a rota, as datas e as pessoas do voo.
const FLIGHT_KEY = ["origin", "destination", "outbound", "return_date", "adults", "children", "infants", "nonstop"];
const norm = (v) => (typeof v === "string" ? v.trim().toLowerCase() : v ?? null);
function same(a, b) {
  if (a.kind !== b.kind) return false;
  if (a.kind === "product") return sameUrl(a.url, b.url);
  if (a.kind === "action") return a.do === b.do && String(a.pct ?? "") === String(b.pct ?? "") && sameSubject(a, b);
  return FLIGHT_KEY.every((k) => norm(a[k]) === norm(b[k]));
}

// Ações sobre a mesma coisa e do mesmo tipo: a mais nova vale (pausar e depois voltar a
// monitorar fica só o "voltar"). O gatilho do alerta é à parte da situação.
const actionGroup = (a) => (a.do === "threshold" ? "threshold" : "status");
const sameSubject = (a, b) =>
  a.kind === "action" && b.kind === "action" && a.target === b.target && a.id === b.id && actionGroup(a) === actionGroup(b);

// Guarda o item. O mesmo pedido já esperando o PC não entra de novo; o que tinha dado erro
// sai e dá lugar ao pedido novo. Ação nova sobre a mesma coisa toma o lugar da anterior.
export function enqueue(queue, item) {
  const waiting = queue.find((i) => !i.error && !i.done && same(i, item));
  if (waiting) return { queue, item: waiting, duplicate: true };
  queue = queue.filter((i) => !(i.error && same(i, item)) && !(!i.done && sameSubject(i, item)));
  return { queue: [...queue, item], item, duplicate: false };
}

// Aplica a resposta do PC: deu certo sai da fila; "tente depois" (retry) continua esperando,
// com o recado; recusa fica com o motivo, sem ser mandada de novo.
export function settle(queue, answer) {
  const item = queue.find((i) => i.req === answer?.req);
  if (!item) return { queue, item: null };
  if (answer.ok && item.kind === "action") {
    // A tela continua mostrando a ação até chegar a lista nova do PC, que já vem com ela.
    return { queue: queue.map((i) => (i === item ? { ...item, done: true } : i)), item };
  }
  if (answer.ok) return { queue: queue.filter((i) => i !== item), item };
  const { error: _error, needsTitle: _needsTitle, note: _note, ...rest } = item;
  const updated = answer.retry
    ? { ...rest, note: answer.error || null }
    : { ...rest, error: answer.error || "O PC não conseguiu cadastrar.", needsTitle: !!answer.needs_title };
  return { queue: queue.map((i) => (i === item ? updated : i)), item: updated };
}

export function remove(queue, req) {
  return queue.filter((i) => i.req !== req);
}

// O que ainda vai para o PC: tudo, menos o que ele recusou ou já fez.
export function sendable(queue) {
  return queue.filter((i) => !i.error && !i.done);
}

// Chegou a lista nova do PC: as ações que ele já fez estão nela.
export function dropDone(queue) {
  return queue.filter((i) => !i.done);
}

const VERBS = {
  monitor: "Voltar a monitorar",
  pause: "Pausar",
  purchased: "Marcar como comprado",
  trash: "Mover para a lixeira",
  restore: "Restaurar",
  block: "Bloquear loja",
  unblock: "Desbloquear loja",
};
const pctText = (pct) => `${String(pct).replace(".", ",")}%`;

export function label(item) {
  if (item.kind === "action") {
    const verb = item.do === "threshold" ? `Alertar com ${pctText(item.pct)} abaixo` : VERBS[item.do] || item.do;
    return item.title ? `${verb}: ${item.title}` : verb;
  }
  if (item.kind === "flight") return `Voo ${item.origin} ${item.return_date ? "⇄" : "→"} ${item.destination}`;
  if (item.title) return item.title;
  try {
    return new URL(item.url).hostname.replace(/^www\./, "");
  } catch {
    return item.url;
  }
}

// A lista do PC com as ações guardadas aplicadas por cima, para a tela mostrar na hora o que
// a pessoa fez. Cada item mudado leva "pending". A lista do PC em si não muda.
const STATUS = { monitor: "monitoring", pause: "paused", purchased: "purchased", restore: "paused" };
const LISTS = { product: "products", flight: "flights", store: "stores" };

export function withPending(snapshot, queue) {
  const actions = (queue || []).filter((i) => i.kind === "action" && !i.error);
  if (!snapshot || !actions.length) return snapshot;
  const view = {
    ...snapshot,
    products: [...(snapshot.products || [])],
    flights: snapshot.flights && [...snapshot.flights],
    stores: snapshot.stores && [...snapshot.stores],
    trash: snapshot.trash && {
      ...snapshot.trash,
      products: [...snapshot.trash.products],
      flights: [...snapshot.trash.flights],
    },
  };
  for (const a of actions) {
    // Já feita pelo PC: vale até a lista nova chegar, mas não está mais esperando.
    const pending = !a.done;
    const list = view[LISTS[a.target]];
    const index = list ? list.findIndex((x) => x.id === a.id) : -1;
    const trashList = view.trash?.[LISTS[a.target]];
    if (a.do === "restore" && trashList) {
      view.trash[LISTS[a.target]] = trashList.filter((x) => x.id !== a.id);
    }
    if (index < 0) continue;
    const row = list[index];
    if (a.do === "trash") {
      list.splice(index, 1);
      if (trashList) {
        const gone = { id: row.id, title: row.title, ...(a.target === "product" ? { image: row.image ?? null } : {}), trashed_at: a.at, pending };
        view.trash[LISTS[a.target]] = [gone, ...view.trash[LISTS[a.target]]];
      }
    } else if (a.do === "threshold") {
      const changed = { ...row, threshold: String(a.pct), pending };
      if (a.target === "flight" && row.reference) {
        changed.alert_price = (Number(row.reference) * (1 - Number(a.pct) / 100)).toFixed(2);
      }
      list[index] = changed;
    } else if (a.do === "block" || a.do === "unblock") {
      list[index] = { ...row, enabled: a.do === "unblock", pending };
    } else if (STATUS[a.do]) {
      list[index] = { ...row, status: STATUS[a.do], pending };
    }
  }
  return view;
}
