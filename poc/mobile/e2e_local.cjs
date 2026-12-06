// Teste de ponta a ponta da prova de conceito, sem internet: relay local + PC + Chromium.
// Uso: node e2e_local.cjs "<link de pareamento que o pc.py mostrou>"
// (antes, rode relay_local.py, o pc.py com --relay ws://127.0.0.1:7447 e um servidor em web/)
const { chromium } = require("playwright");

const url = process.argv[2];
const base = url.split("#")[0];

function check(ok, what) {
  console.log(`${ok ? "ok    " : "FALHOU"} ${what}`);
  if (!ok) process.exitCode = 1;
}

const statusHas = (page, text) =>
  page.waitForFunction((t) => document.querySelector("#status").textContent.includes(t), text, {
    timeout: 15000,
  });

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ permissions: ["notifications"] });

  // 1. Pareamento e conexão direta.
  const page = await ctx.newPage();
  await page.goto(url);
  await page.click("#paste");
  await statusHas(page, "conexão direta");
  check(true, "conexão direta abriu e a lista chegou");
  check((await page.$$("#list li")).length > 0, "lista de produtos aparece");
  await page.close();

  // 2. Rede que bloqueia a conexão direta: a lista vem da caixa postal.
  const blocked = await ctx.newPage();
  await blocked.addInitScript(() => {
    window.RTCPeerConnection = class {
      constructor() {
        throw new Error("bloqueado no teste");
      }
    };
  });
  await blocked.goto(base);
  await statusHas(blocked, "caixa postal");
  check(true, "sem conexão direta, a caixa postal mostra o PC ligado");
  await blocked.close();

  // 3. PC desligado há 3 horas: aviso e lista salva.
  const off = await ctx.newPage();
  await off.addInitScript(() => {
    window.RTCPeerConnection = class {
      constructor() {
        throw new Error("PC desligado");
      }
    };
    window.WebSocket = class {
      constructor() {
        setTimeout(() => this.onclose && this.onclose(), 10);
      }
      send() {}
    };
    localStorage.setItem("pm.mailboxAt", String(Math.floor(Date.now() / 1000) - 3 * 3600));
  });
  await off.goto(base);
  await off.waitForTimeout(1500);
  const text = await off.textContent("#status");
  check(text.includes("PC desligado") && text.includes("não estão sendo atualizados"), `aviso: "${text}"`);
  check((await off.$$("#list li")).length > 0, "lista da última sincronização continua visível");
  if (process.env.SHOT) await off.screenshot({ path: process.env.SHOT });
  await browser.close();
})();
