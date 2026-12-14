// Teste de ponta a ponta: o app do PC de verdade (com banco, tela Aparelhos e sincronização), um
// relay Nostr local e o app do celular no Chromium, com uma câmera de mentira mostrando o QR
// code da tela do PC. Mede o fluxo que a pessoa faz: abrir o app, ler o QR code, ver os preços.
//
//   npm run build && npm run e2e      (precisa do uv e do Python do projeto)

import { spawn, spawnSync } from "node:child_process";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { extname, join } from "node:path";
import { createRequire } from "node:module";

// require (e não import) para achar também o Playwright instalado globalmente (NODE_PATH).
const { chromium } = createRequire(import.meta.url)("playwright");

const ROOT = new URL("../..", import.meta.url).pathname;
const MOBILE = new URL("..", import.meta.url).pathname;
const PC_PORT = 18765;
const APP_PORT = 18099;
const work = mkdtempSync(join(tmpdir(), "pm-e2e-"));
const children = [];
let failures = 0;

function check(ok, what) {
  console.log(`${ok ? "ok    " : "FALHOU"} ${what}`);
  if (!ok) failures++;
}

function run(args, { waitFor } = {}) {
  const child = spawn("uv", ["run", "--no-sync", "python", ...args], { cwd: ROOT, env: { ...process.env, NO_PROXY: "127.0.0.1,localhost" } });
  children.push(child);
  let out = "";
  child.stdout.on("data", (d) => (out += d));
  child.stderr.on("data", (d) => process.stderr.write(d));
  if (!waitFor) return { child };
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`não subiu: ${args.join(" ")}`)), 60000);
    child.stdout.on("data", () => {
      const m = waitFor.exec(out);
      if (m) {
        clearTimeout(timer);
        resolve({ child, match: m });
      }
    });
  });
}

async function waitHttp(url) {
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(url)).ok) return;
    } catch { /* ainda subindo */ }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`${url} não respondeu`);
}

function serveDist() {
  const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png", ".webmanifest": "application/manifest+json" };
  const server = createServer((req, res) => {
    const path = new URL(req.url, "http://x").pathname;
    const file = join(MOBILE, "dist", path === "/" ? "index.html" : path);
    try {
      const body = readFileSync(file);
      res.writeHead(200, { "content-type": types[extname(file)] || "application/octet-stream" });
      res.end(body);
    } catch {
      res.writeHead(404).end();
    }
  });
  return new Promise((resolve) => server.listen(APP_PORT, "127.0.0.1", () => resolve(server)));
}

const launch = (args = []) =>
  chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined, args });

async function main() {
  const { match } = await run([join(MOBILE, "e2e/relay.py")], { waitFor: /(ws:\/\/127\.0\.0\.1:\d+)/ });
  const relayUrl = match[1];
  const appUrl = `http://127.0.0.1:${APP_PORT}/`;
  const server = await serveDist();
  const pc = run([join(MOBILE, "e2e/pc.py"), join(work, "pc"), String(PC_PORT), relayUrl, appUrl]);
  await waitHttp(`http://127.0.0.1:${PC_PORT}/health`);

  // 1. No PC: tela Aparelhos (o menu não tem mais Celular), "Adicionar aparelho", QR code na tela.
  const desktop = await launch();
  const pcPage = await desktop.newPage({ baseURL: `http://127.0.0.1:${PC_PORT}` });
  await pcPage.goto("/mobile");
  check(new URL(pcPage.url()).pathname === "/devices", "endereço antigo da tela Celular abre Aparelhos");
  check((await pcPage.locator(".sidenav").getByRole("link", { name: "Celular" }).count()) === 0, "menu sem a aba Celular");
  check(!/Adicionar à Tela de Início/.test(await pcPage.locator("main").innerText()), "Aparelhos abre limpa, sem o passo a passo");
  await pcPage.getByRole("button", { name: "Adicionar aparelho" }).click();
  const link = await pcPage.getByLabel("Link do pareamento").inputValue();
  check((await pcPage.locator("#pairing .qr svg").count()) === 1, "QR code do pareamento na tela");
  const panel = await pcPage.locator(".pairing-panel").innerText();
  check(/Adicionar à Tela de Início/.test(panel) && /Instalar app/.test(panel), "painel do QR ensina a instalar o app do celular");
  check((await pcPage.getByLabel("Código para outro PC").inputValue()).startsWith("PM1-"), "painel do QR mostra o código para outro PC");
  check(link.startsWith(`${appUrl}#p=`), "QR code de pareamento aponta para o app do celular");

  // 1b. iPhone lendo o QR code com a câmera (Safari): pede para instalar e não gasta o código.
  const iphoneBrowser = await launch();
  const iphone = await (await iphoneBrowser.newContext({
    viewport: { width: 390, height: 844 },
    userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
  })).newPage();
  await iphone.goto(link);
  await iphone.locator(".hint").waitFor();
  check(/continua valendo/.test(await iphone.locator(".hint").innerText()), "iPhone no Safari pede para instalar antes de conectar");
  check((await iphone.evaluate(() => location.hash)) === "#/", "código some do endereço do Safari");
  await iphoneBrowser.close();

  // 2. No celular: abre o app e lê o QR code com a câmera.
  const video = join(work, "qr.y4m");
  spawnSync("uv", ["run", "--no-sync", "python", join(MOBILE, "e2e/qr_video.py"), link, video], { cwd: ROOT, stdio: "inherit" });
  const phoneBrowser = await launch([
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    `--use-file-for-fake-video-capture=${video}`,
  ]);
  const phoneCtx = await phoneBrowser.newContext({
    viewport: { width: 390, height: 844 },
    userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36",
    permissions: ["camera"],
  });
  const phone = await phoneCtx.newPage();
  phone.on("pageerror", (e) => check(false, `erro na página do celular: ${e.message}`));
  await phone.goto(appUrl);
  await phone.screenshot({ path: join(work, "pareamento.png") });
  await phone.getByRole("button", { name: "Ler QR code" }).click();

  // 3. Funciona: lista com os preços do PC e o status de conectado.
  await phone.locator(".products .row-card").first().waitFor({ timeout: 30000 });
  const titles = await phone.locator(".products .row-card h3").allTextContents();
  check(titles.includes("Lava-louças 14 serviços") && titles.includes("Cooktop de indução 4 bocas"), `lista chegou no celular: ${titles.join(", ")}`);
  check(/R\$\s?3\.299,00/.test(await phone.locator(".products").innerText()), "menor preço aparece na lista");
  await phone.locator(".status.ok").waitFor({ timeout: 30000 });
  check(/PC conectado/.test(await phone.locator(".status").innerText()), "status mostra o PC conectado");
  await phone.screenshot({ path: join(work, "lista.png") });
  const tabs = await phone.locator("#nav .nav-label").allTextContents();
  check(tabs.join(",") === "Produtos,Voos,Lojas,Lixeira,Ajustes", `menu com as abas do PC: ${tabs.join(", ")}`);

  // 3b. Adicionar produto pelo celular: o PC lê o link, salva e a lista do celular já traz.
  await phone.locator(".page-head a[href='#/add']").click();
  await phone.locator("#add-url").fill("https://www.kabum.com.br/produto/999/air-fryer-e2e");
  // A lista nova ou o sinal de vida do PC podem chegar enquanto a pessoa digita: a tela
  // redesenha, mas o link digitado continua lá.
  await phone.evaluate(() => dispatchEvent(new Event("online")));
  check(
    (await phone.locator("#add-url").inputValue()) === "https://www.kabum.com.br/produto/999/air-fryer-e2e",
    "link digitado continua na tela quando chega novidade do PC",
  );
  await phone.getByRole("button", { name: "Adicionar" }).click();
  const added = await phone.locator(".notice").waitFor({ timeout: 30000 }).then(() => true, () => false);
  check(added && /Air fryer 5 litros.*entrou na lista/.test(await phone.locator(".notice").innerText()),
    "produto adicionado pelo celular entra na lista do PC");
  await phone.locator(".products .row-card h3", { hasText: "Air fryer 5 litros" }).waitFor({ timeout: 30000 });
  check(true, "lista do celular já mostra o produto novo");
  await phone.screenshot({ path: join(work, "adicionado.png") });
  await pcPage.goto("/");
  check(/Air fryer 5 litros/.test(await pcPage.locator("main").innerText()), "PC mostra o produto que veio do celular");

  // O PC passa a listar o celular: menu Aparelhos, um card por aparelho.
  await pcPage.locator(".sidenav").getByRole("link", { name: "Aparelhos" }).click();
  await pcPage.locator(".device-card h3").first().waitFor({ timeout: 20000 });
  check((await pcPage.locator(".device-card h3").first().innerText()) === "Android", "menu Aparelhos mostra o celular num card");
  await pcPage.getByRole("button", { name: "Renomear Android" }).click();
  await pcPage.getByLabel("Apelido").fill("Celular da cozinha");
  await pcPage.getByRole("button", { name: "Salvar" }).click();
  await pcPage.locator(".device-card h3", { hasText: "Celular da cozinha" }).waitFor({ timeout: 10000 });
  check((await pcPage.locator(".device-card .device-model").first().innerText()) === "Android", "apelido no card, com o nome do aparelho embaixo");

  // 4. Conexão direta: o PC manda a lista pelo WebRTC (além da caixa postal nos relays).
  const direct = await phone.waitForFunction(() => document.body.dataset.link === "direct", null, { timeout: 30000 })
    .then(() => true, () => false);
  check(direct, "conexão direta com o PC aberta");

  // 5. Página do produto: ofertas, botão da loja e gráfico.
  await phone.locator(".products .row-card").first().click();
  await phone.locator(".offers tbody tr").first().waitFor();
  check((await phone.locator(".offers tbody tr").count()) === 2, "produto mostra as duas lojas");
  check((await phone.locator(".hero-actions").getByRole("link", { name: /Abrir loja/ }).count()) === 1, "botão Abrir loja");
  check((await phone.locator(".chart svg").count()) === 1, "gráfico do histórico");
  check((await phone.locator(".chart .line-best").count()) === 1 && (await phone.locator(".chart .line-avg").count()) === 1,
    "gráfico com as duas linhas do PC (menor preço do dia e valor médio)");
  await phone.getByRole("button", { name: "Por loja" }).click();
  check((await phone.locator(".chart .line-s1").count()) === 1 && (await phone.locator(".chart .line-s2").count()) === 1
    && (await phone.locator(".chart .line-best").count()) === 0, "Por loja mostra uma linha por loja");
  await phone.screenshot({ path: join(work, "produto-por-loja.png"), fullPage: true });
  await phone.getByRole("button", { name: "Menor preço e média" }).click();
  await phone.getByRole("button", { name: "7 dias" }).click();
  check(/class="period on" data-period="7"/.test(await phone.locator(".periods").innerHTML()), "período 7 dias escolhido");
  await phone.locator(".chart svg").click();
  check(await phone.locator(".chart-tip").isVisible(), "toque no gráfico mostra o dia");
  await phone.screenshot({ path: join(work, "produto.png"), fullPage: true });
  await pcPage.goto("/devices");
  await pcPage.screenshot({ path: join(work, "pc-aparelhos.png"), fullPage: true });
  await phone.goto(appUrl + "#/");

  // 6. PC desligado: o celular continua com a lista e avisa que não está atualizando. O relógio
  // do celular é adiantado 20 minutos: o último sinal de vida do PC fica velho.
  pc.child.kill();
  await new Promise((r) => setTimeout(r, 1500));
  await phone.clock.setFixedTime(new Date(Date.now() + 20 * 60 * 1000));
  await phone.reload();
  check(/Procurando o PC/.test(await phone.locator(".status").innerText()), "ao abrir, procura o PC antes de acusar desligado");
  // 40 segundos depois, sem nenhum sinal do PC: aí sim o aviso.
  await phone.clock.setFixedTime(new Date(Date.now() + 20 * 60 * 1000 + 40 * 1000));
  await phone.locator(".status.warn").waitFor({ timeout: 45000 });
  const warn = await phone.locator(".status").innerText();
  check(/PC desligado ou app fechado/.test(warn) && /não estão sendo atualizados/.test(warn), `aviso com o PC desligado: "${warn}"`);
  check((await phone.locator(".products .row-card").count()) === 3, "lista da última sincronização continua visível");
  await phone.screenshot({ path: join(work, "pc-desligado.png") });

  // 6b. Cadastrar com o PC desligado: o produto fica guardado no celular, em "Aguardando o PC".
  const offlineLink = "https://www.kabum.com.br/produto/1000/ventilador-e2e";
  await phone.locator(".page-head a[href='#/add']").click();
  await phone.locator("#add-url").fill(offlineLink);
  await phone.getByRole("button", { name: "Adicionar" }).click();
  await phone.locator(".queue").waitFor({ timeout: 5000 });
  check(/Guardado no celular/.test(await phone.locator(".notice").innerText()), "com o PC desligado, o cadastro é guardado na hora");
  check(/Aguardando o PC/.test(await phone.locator(".queue").innerText()) && /kabum\.com\.br/.test(await phone.locator(".queue").innerText()),
    "lista mostra o produto aguardando o PC");

  // 6c. Voo com o PC desligado: mesma fila.
  await phone.locator(".page-head a[href='#/add']").click();
  await phone.getByRole("tab", { name: "Voo" }).click();
  await phone.locator("#origin").fill("São Paulo (GRU, CGH)");
  await phone.locator("#destination").fill("Lisboa");
  await phone.locator("input[name=outbound]").fill("2027-03-12");
  await phone.locator("input[name=return_date]").fill("2027-03-26");
  await phone.locator("#pax summary").click();
  await phone.getByRole("button", { name: "Mais adultos" }).click();
  await phone.getByRole("button", { name: "Pronto" }).click();
  check((await phone.locator("#pax-text").innerText()) === "2 adultos", "escolhe as pessoas como no PC");
  await phone.screenshot({ path: join(work, "adicionar-voo.png"), fullPage: true });
  await phone.getByRole("button", { name: "Monitorar voo" }).click();
  await phone.locator(".queue li").nth(1).waitFor({ timeout: 5000 });
  check(/Voo São Paulo \(GRU, CGH\) ⇄ Lisboa/.test(await phone.locator(".queue").innerText()), "voo também fica aguardando o PC");
  await phone.screenshot({ path: join(work, "aguardando-pc.png"), fullPage: true });

  // 6d. Ações com o PC desligado: pausar um produto, bloquear uma loja e restaurar da lixeira.
  // A tela já mostra o resultado, marcado como aguardando o PC.
  await phone.locator(".products .row-card a", { hasText: "Cooktop de indução 4 bocas" }).click();
  await phone.locator(".hero [role=switch]").click();
  await phone.locator(".hero .tag-pending").waitFor({ timeout: 5000 });
  check((await phone.locator(".hero [role=switch]").getAttribute("aria-checked")) === "false", "pausar no celular já mostra pausado");
  await phone.screenshot({ path: join(work, "acao-pausar.png"), fullPage: true });
  await phone.locator("#nav a[href='#/lojas']").click();
  phone.once("dialog", (d) => d.accept());
  await phone.locator(".store", { hasText: "Casas Bahia" }).getByRole("button", { name: "Bloquear" }).click();
  await phone.locator(".store-blocked", { hasText: "Casas Bahia" }).waitFor({ timeout: 5000 });
  check(/Aguardando o PC/.test(await phone.locator(".store-blocked", { hasText: "Casas Bahia" }).innerText()), "loja bloqueada no celular aguarda o PC");
  await phone.screenshot({ path: join(work, "acao-loja.png"), fullPage: true });
  await phone.locator("#nav a[href='#/lixeira']").click();
  await phone.locator(".row-trash", { hasText: "Mouse velho" }).getByRole("button", { name: "Restaurar" }).click();
  const restored = await phone.waitForFunction(() => !/Mouse velho/.test(document.querySelector("main").innerText), null, { timeout: 5000 })
    .then(() => true, () => false);
  check(restored, "restaurar no celular já tira da lixeira");
  await phone.locator("#nav a[href='#/']").click();
  await phone.locator(".queue").waitFor();
  check((await phone.locator(".queue li").count()) === 5, "ações também ficam em Aguardando o PC");
  await phone.screenshot({ path: join(work, "acoes-aguardando.png"), fullPage: true });

  // 7. Sem internet no celular: abre do cache, com o que está esperando o PC.
  await phoneCtx.setOffline(true);
  await phone.reload();
  check((await phone.locator(".products .row-card").count()) === 3, "abre sem internet, com a lista salva");
  check(/Sem internet/.test(await phone.locator(".status").innerText()), "status diz que está sem internet");
  check((await phone.locator(".queue li").count()) === 5, "cadastros e ações guardados continuam lá sem internet");

  // 8. O PC liga de novo, com o app do celular fechado: ele pega o cadastro guardado nos relays.
  await phoneCtx.setOffline(false);
  await phone.close();
  const pcAgain = run([join(MOBILE, "e2e/pc.py"), join(work, "pc"), String(PC_PORT), relayUrl, appUrl]);
  await waitHttp(`http://127.0.0.1:${PC_PORT}/health`);
  const arrived = await pcPage.waitForFunction(
    async () => /Ventilador de teto/.test(await (await fetch("/")).text()), null, { timeout: 30000, polling: 1000 },
  ).then(() => true, () => false);
  await pcPage.goto("/");
  check(arrived, "PC ligado de novo cadastra o produto guardado no celular, sem o celular aberto");
  check(((await pcPage.locator("main").innerText()).match(/Ventilador de teto/g) || []).length === 1, "cadastrado uma vez só");
  await pcPage.goto("/voos");
  check(/São Paulo ⇄ Lisboa/.test(await pcPage.locator("main").innerText()), "PC cadastra o voo guardado no celular");
  const actionsDone = await pcPage.waitForFunction(async () => {
    const stores = await (await fetch("/stores")).text();
    const trash = await (await fetch("/trash")).text();
    const list = await (await fetch("/")).text();
    return /store-blocked[\s\S]*Casas Bahia/.test(stores.split("Liberadas")[0]) && !/Mouse velho/.test(trash)
      && /Mouse velho/.test(list);
  }, null, { timeout: 30000, polling: 1000 }).then(() => true, () => false);
  check(actionsDone, "PC faz as ações guardadas no celular: bloqueia a loja e restaura da lixeira");
  await pcPage.goto("/");
  const cooktop = pcPage.locator(".row-card", { hasText: "Cooktop de indução 4 bocas" });
  check((await cooktop.getAttribute("class")).includes("is-off"), "PC pausa o produto pausado no celular");
  await pcPage.goto("/");
  // Ao abrir o app do celular, a resposta do PC tira o item da fila e avisa.
  const phoneAgain = await phoneCtx.newPage();
  phoneAgain.on("pageerror", (e) => check(false, `erro na página do celular: ${e.message}`));
  await phoneAgain.goto(appUrl + "#/");
  const cleared = await phoneAgain.waitForFunction(() => !document.querySelector(".queue"), null, { timeout: 30000 })
    .then(() => true, () => false);
  check(cleared, "celular tira o item de Aguardando o PC quando o PC responde");
  const notices = await phoneAgain.locator(".notice").innerText().catch(() => "");
  check(/entr(ou|aram) na lista/.test(notices), `celular avisa que o cadastro guardado entrou na lista: "${notices}"`);
  await phoneAgain.locator(".products .row-card h3", { hasText: "Ventilador de teto" }).waitFor({ timeout: 30000 }).catch(() => {});
  check((await phoneAgain.locator(".products .row-card h3", { hasText: "Ventilador de teto" }).count()) === 1, "lista do celular traz o produto");
  await phoneAgain.screenshot({ path: join(work, "entregue.png") });
  // 8b. Voos, Lojas e Lixeira do PC no celular.
  await phoneAgain.locator(".status.ok").waitFor({ timeout: 30000 }).catch(() => {});
  await phoneAgain.locator("#nav a[href='#/voos']").click();
  await phoneAgain.locator(".row-card h3", { hasText: "Rio de Janeiro → Salvador" }).waitFor({ timeout: 10000 });
  const voos = await phoneAgain.locator("main").innerText();
  check(/R\$\s?780,00/.test(voos), "Voos mostra o menor preço do voo do PC");
  check(/São Paulo ⇄ Lisboa/.test(voos), "Voos traz o voo cadastrado pelo celular com o PC desligado");
  await phoneAgain.screenshot({ path: join(work, "voos.png"), fullPage: true });
  await phoneAgain.locator(".row-card a", { hasText: "Rio de Janeiro → Salvador" }).click();
  await phoneAgain.locator(".hero").waitFor();
  const voo = await phoneAgain.locator("main").innerText();
  check(/G3 1234/.test(voo) && /07:10 → 09:20/.test(voo), "página do voo mostra as opções de hoje");
  check((await phoneAgain.locator("[data-chart]").count()) === 1, "página do voo tem o gráfico");
  check(/Preço baixo/.test(voo), "página do voo diz o que o Google acha do preço");
  await phoneAgain.screenshot({ path: join(work, "voo.png"), fullPage: true });
  await phoneAgain.locator("#nav a[href='#/lojas']").click();
  await phoneAgain.locator(".store-grid").first().waitFor();
  const blockedText = await phoneAgain.locator(".store-grid").first().innerText();
  check(/Magalu/.test(blockedText) && /Casas Bahia/.test(blockedText), "Lojas mostra as lojas bloqueadas no PC");
  check(!/Aguardando o PC/.test(blockedText), "loja bloqueada pelo PC deixa de aguardar");
  const hue = await phoneAgain.locator(".store .avatar").first().evaluate((el) => el.style.getPropertyValue("--hue"));
  check(hue !== "", "cada loja com a sua cor, como no PC");
  await phoneAgain.screenshot({ path: join(work, "lojas.png"), fullPage: true });
  await phoneAgain.locator("#nav a[href='#/lixeira']").click();
  await phoneAgain.locator(".row-trash").first().waitFor();
  check(/Fone antigo/.test(await phoneAgain.locator("main").innerText()), "Lixeira mostra o produto da lixeira do PC");
  check(/28 dias/.test(await phoneAgain.locator(".row-trash", { hasText: "Fone antigo" }).innerText()), "Lixeira diz em quantos dias apaga");
  check(!/Mouse velho/.test(await phoneAgain.locator("main").innerText()), "o restaurado no celular saiu da lixeira do PC");
  await phoneAgain.screenshot({ path: join(work, "lixeira.png"), fullPage: true });
  await phoneAgain.goto(appUrl + "#/settings");
  await phoneAgain.locator(".settings").waitFor();
  await phoneAgain.screenshot({ path: join(work, "ajustes.png") });

  // 9. Remover o aparelho no PC: confirma na janela do app e o card some.
  await pcPage.goto("/devices");
  await pcPage.locator(".device-card").getByRole("button", { name: "Remover" }).click();
  await pcPage.getByRole("dialog").getByRole("button", { name: "Remover" }).click();
  await pcPage.waitForURL(/msg=device_removed/);
  check((await pcPage.locator(".device-card").count()) === 0, "remover tira o aparelho da lista");
  check(/Nenhum aparelho conectado/.test(await pcPage.locator("main").innerText()), "lista vazia depois de remover");
  await pcPage.getByRole("button", { name: "Adicionar aparelho" }).click();
  const shown = await pcPage.locator("#pairing .qr svg").waitFor({ timeout: 10000 }).then(() => true, () => false);
  check(shown, "Adicionar aparelho mostra o QR code em Aparelhos");
  await pcPage.screenshot({ path: join(work, "pc-adicionar.png"), fullPage: true });

  pcAgain.child.kill();

  await desktop.close();
  await phoneBrowser.close();
  server.close();
  console.log(`\nCapturas em ${work}`);
}

main()
  .catch((e) => {
    console.error(e);
    failures++;
  })
  .finally(() => {
    for (const child of children) child.kill();
    process.exit(failures ? 1 : 0);
  });
