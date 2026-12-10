// Tema do app: Sistema (segue o claro/escuro do aparelho), Claro ou Escuro.
// O mesmo arquivo serve o PC (app/web/static) e o celular (copiado pelo mobile/build.mjs).
// Carregado no <head>, antes da tela aparecer: assim ela já nasce na cor certa, sem piscar.
//
// - A escolha fica guardada no aparelho (localStorage "pm-tema").
// - <html data-theme="light|dark"> é o tema em uso; o CSS pinta a partir dele.
// - Botões com data-theme-option="system|light|dark" trocam a escolha (aria-pressed marca a atual).
// - <link id="favicon" data-light data-dark>: a aba troca de ícone junto.
// - Na janela do PC (pywebview), avisa o Python para trocar o ícone da barra de tarefas.
(function () {
  const KEY = "pm-tema";
  const CHOICES = ["system", "light", "dark"];
  const media = matchMedia("(prefers-color-scheme: dark)");

  function choice() {
    let saved = null;
    try { saved = localStorage.getItem(KEY); } catch { /* sem armazenamento: segue o sistema */ }
    return CHOICES.includes(saved) ? saved : "system";
  }

  function apply() {
    const current = choice();
    const dark = current === "dark" || (current === "system" && media.matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    const icon = document.getElementById("favicon");
    if (icon) icon.setAttribute("href", icon.dataset[dark ? "dark" : "light"]);
    document.querySelectorAll("[data-theme-option]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.themeOption === current));
    });
    window.pywebview?.api?.theme?.(dark);
  }

  function choose(option) {
    try { localStorage.setItem(KEY, option); } catch { /* vale só até fechar */ }
    apply();
  }

  media.addEventListener("change", apply);
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-theme-option]");
    if (button) choose(button.dataset.themeOption);
  });
  document.addEventListener("DOMContentLoaded", apply); // botões e favicon que vêm depois do <head>
  document.addEventListener("htmx:afterSwap", apply); // telas trocadas pelo HTMX
  window.addEventListener("pywebviewready", apply); // a ponte com o Python chega depois da página

  globalThis.PMTheme = { choice, choose, apply };
  apply();
})();
