// Service worker da prova de conceito: deixa o app abrir sem internet e mostra as notificações.
const CACHE = "pm-poc-v1";
const SHELL = ["./", "index.html", "app.js", "manifest.webmanifest", "icon.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET" || new URL(e.request.url).origin !== location.origin) return;
  // Rede primeiro (pega a versão nova), cache quando estiver sem internet.
  e.respondWith(
    fetch(e.request)
      .then((r) => { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); return r; })
      .catch(() => caches.match(e.request, { ignoreSearch: true })),
  );
});

self.addEventListener("push", (e) => {
  const data = e.data ? e.data.json() : { title: "Price Monitor", body: "" };
  e.waitUntil(self.registration.showNotification(data.title, { body: data.body, icon: "icon.png", data }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: "window" }).then((list) =>
    list.length ? list[0].focus() : self.clients.openWindow("./")));
});
