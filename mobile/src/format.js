// Formatos de tela: reais, porcentagem e datas no fuso e no idioma do celular.

const BRL = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

export const money = (value) => (value == null ? "—" : BRL.format(Number(value)));

export function pct(value) {
  if (value == null) return "";
  const n = Math.round(Number(value));
  if (n === 0) return "0%";
  return `${n > 0 ? "+" : "−"}${Math.abs(n)}%`;
}

export function ago(seconds, now = Date.now() / 1000) {
  const s = Math.max(0, now - seconds);
  if (s < 90) return "agora há pouco";
  if (s < 3600) return `há ${Math.round(s / 60)} min`;
  if (s < 86400) return `há ${Math.round(s / 3600)} h`;
  const days = Math.round(s / 86400);
  return `há ${days} ${days === 1 ? "dia" : "dias"}`;
}

export const when = (seconds) =>
  new Date(seconds * 1000).toLocaleString("pt-BR", {
    weekday: "short",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
