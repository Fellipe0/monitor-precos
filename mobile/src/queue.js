// Fila do que foi cadastrado no celular esperando o PC (produtos e, mais tarde, voos).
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
  return FLIGHT_KEY.every((k) => norm(a[k]) === norm(b[k]));
}

// Guarda o item. O mesmo cadastro já esperando o PC não entra de novo; o que tinha dado erro
// sai e dá lugar ao pedido novo.
export function enqueue(queue, item) {
  const waiting = queue.find((i) => !i.error && same(i, item));
  if (waiting) return { queue, item: waiting, duplicate: true };
  queue = queue.filter((i) => !(i.error && same(i, item)));
  return { queue: [...queue, item], item, duplicate: false };
}

// Aplica a resposta do PC: deu certo sai da fila; "tente depois" (retry) continua esperando,
// com o recado; recusa fica com o motivo, sem ser mandada de novo.
export function settle(queue, answer) {
  const item = queue.find((i) => i.req === answer?.req);
  if (!item) return { queue, item: null };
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

// O que ainda vai para o PC: tudo, menos o que ele recusou.
export function sendable(queue) {
  return queue.filter((i) => !i.error);
}

export function label(item) {
  if (item.kind === "flight") return `Voo ${item.origin} ${item.return_date ? "⇄" : "→"} ${item.destination}`;
  if (item.title) return item.title;
  try {
    return new URL(item.url).hostname.replace(/^www\./, "");
  } catch {
    return item.url;
  }
}
