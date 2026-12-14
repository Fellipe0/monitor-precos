// Monta o app em dist/: o código num arquivo só (sem CDN), os arquivos de public/ e a versão
// (a do app do PC, pyproject.toml) no service worker, para o celular trocar o cache a cada versão.
import { build } from "esbuild";
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";

const version = /^version = "(.+)"$/m.exec(readFileSync("../pyproject.toml", "utf-8"))[1];
const stamp = `${version}-${Date.now().toString(36)}`;

rmSync("dist", { recursive: true, force: true });
mkdirSync("dist");
cpSync("public", "dist", { recursive: true });
// O visual é o do PC: o mesmo CSS responsivo do app (só uma fonte da verdade).
cpSync("../app/web/static/app.css", "dist/desktop.css");
await build({
  entryPoints: ["src/main.js"],
  bundle: true,
  format: "esm",
  minify: true,
  target: ["safari16", "chrome110"],
  outfile: "dist/app.js",
  define: { "globalThis.__APP_VERSION__": JSON.stringify(version) },
});
const sw = readFileSync("dist/sw.js", "utf-8").replace("__APP_VERSION__", stamp);
writeFileSync("dist/sw.js", sw);
console.log(`dist/ pronto (versão ${version})`);
