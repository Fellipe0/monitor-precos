// Service worker: o app abre sem internet (a lista salva continua visível) e mostra os alertas
// de preço baixo que o PC manda (Web Push), mesmo com o app fechado.
const CACHE = "pm-__APP_VERSION__";
const SHELL = ["./", "index.html", "app.js", "app.css", "manifest.webmanifest", "icon-192.png", "icon-dark-192.png", "icon-512.png", "theme.js", "wordmark-line-light.svg", "wordmark-line-dark.svg", "wordmark-stack-light.svg", "wordmark-stack-dark.svg", "apple-touch-icon.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  // Rede primeiro (pega a versão nova do app); sem internet, o que está guardado.
  e.respondWith(
    fetch(e.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
        return response;
      })
      .catch(() => caches.match(e.request, { ignoreSearch: true }).then((r) => r || caches.match("index.html"))),
  );
});

self.addEventListener("push", (e) => {
  let data = {};
  try { data = e.data ? e.data.json() : {}; } catch { data = { title: "Price Monitor", body: e.data?.text() }; }
  e.waitUntil(
    self.registration.showNotification(data.title || "Price Monitor", {
      body: data.body || "",
      icon: "icon-192.png",
      badge: "icon-192.png",
      tag: data.product ? `produto-${data.product}` : undefined,
      data,
    }),
  );
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const product = e.notification.data?.product;
  const target = product ? `./#/p/${product}` : "./#/";
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const client of list) {
        client.postMessage({ open: product });
        return client.focus();
      }
      return self.clients.openWindow(target);
    }),
  );
});
