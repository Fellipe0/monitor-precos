// A faixa do topo: o PC está atualizando os preços ou não? Regra pura, testada à parte.
import { ago, when } from "./format.js";

// O PC manda um sinal de vida a cada 5 minutos com o app aberto (app/mobile/sync.py).
export const ONLINE_WINDOW = 12 * 60;
const GIVE_UP = 30;

export function status(state, now = Date.now() / 1000) {
  const { direct, snapshot, lastBeat, online, startedAt = now } = state;
  if (!online) {
    return {
      tone: "off",
      text: snapshot
        ? `Sem internet no celular. Mostrando os dados salvos de ${when(snapshot.generated_at)}.`
        : "Sem internet no celular.",
    };
  }
  const pcOn = direct || (lastBeat && now - lastBeat < ONLINE_WINDOW);
  if (pcOn && snapshot) {
    return {
      tone: "ok",
      text: `PC conectado · atualizado ${ago(Math.max(snapshot.generated_at, lastBeat || 0), now)}`,
    };
  }
  // Logo depois de abrir (ou de voltar ao app) os relays ainda estão reconectando: o sinal de
  // vida guardado chega em segundos. Antes disso, não dá para dizer que o PC está desligado.
  if (snapshot && now - startedAt < GIVE_UP) {
    return { tone: "off", text: "Procurando o PC…" };
  }
  if (snapshot) {
    const since = Math.max(lastBeat || 0, snapshot.generated_at);
    return {
      tone: "warn",
      text:
        `PC desligado ou app fechado desde ${when(since)}. Os preços não estão sendo ` +
        `atualizados; você está vendo a última sincronização.`,
    };
  }
  if (now - startedAt < GIVE_UP) return { tone: "off", text: "Conectando ao PC…" };
  return {
    tone: "warn",
    text: "Não encontrei o PC. Ele precisa estar ligado, com o Price Monitor aberto.",
  };
}
