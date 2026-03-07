/* ================================================================
   SERVICE WORKER — Finanças Pro v46.0
   Estratégia: Cache-first para assets estáticos,
               Network-first para páginas HTML com fallback de cache.
   Push Notifications: suporte nativo via Web Push API.
   ================================================================ */

const CACHE_NAME = 'financas-pro-v46-0';
const OFFLINE_URL = '/offline';

// FIX E01: Removido '/static/css/app.css' (não existe) do precache.
// FIX E03: Mantido apenas o essencial; navegação usa cache como fallback real.
const PRECACHE_URLS = [
  '/offline',
  '/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
];

// ── Instalação: pré-carga item a item (não falha tudo por um item) ──────────
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async cache => {
      // Adicionamos cada URL individualmente: se uma falhar, as outras são cacheadas
      for (const url of PRECACHE_URLS) {
        try {
          await cache.add(url);
        } catch (err) {
          console.warn('[SW] Precache falhou para:', url, err);
        }
      }
    })
  );
  self.skipWaiting();
});

// ── Ativação: limpa caches antigos ─────────────────────────────────────────
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(
        keys
          .filter(k => k !== CACHE_NAME)
          .map(k => caches.delete(k))
      )
    )
  );
  self.clients.claim();
});

// ── Fetch: estratégia por tipo de recurso ───────────────────────────────────
self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);

  // Ignora requisições não-HTTP e de outros domínios (exceto CDN críticos)
  if (!request.url.startsWith('http')) return;
  if (url.origin !== self.location.origin &&
      !url.hostname.includes('cdn.jsdelivr.net') &&
      !url.hostname.includes('fonts.googleapis.com') &&
      !url.hostname.includes('fonts.gstatic.com')) {
    return;
  }

  // APIs e formulários: sempre rede, sem cache
  if (request.method !== 'GET' ||
      url.pathname.startsWith('/api/') ||
      url.pathname.includes('csrf')) {
    return;
  }

  // Navegação HTML — Network-first com fallback apenas para /offline.
  // Segurança: não cacheamos páginas HTML do app (podem conter dados financeiros).
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).catch(() => caches.match(OFFLINE_URL))
    );
    return;
  }

  // FIX E03: manifest.json incluído na regra de cache estático
  if (url.pathname.startsWith('/static/') ||
      url.pathname.endsWith('.js') ||
      url.pathname.endsWith('.css') ||
      url.pathname.endsWith('.json') ||
      url.pathname.endsWith('.woff2') ||
      url.pathname.endsWith('.png') ||
      url.pathname.endsWith('.ico')) {
    event.respondWith(
      caches.match(request).then(cached => {
        if (cached) return cached;
        return fetch(request).then(response => {
          if (response && response.status === 200) {
            const responseClone = response.clone();
            caches.open(CACHE_NAME).then(cache => {
              cache.put(request, responseClone);
            });
          }
          return response;
        }).catch(() => new Response('', { status: 408 }));
      })
    );
    return;
  }
});

// ================================================================
// PUSH NOTIFICATIONS (v24)
// ================================================================

self.addEventListener('push', event => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: 'Finanças Pro', body: event.data ? event.data.text() : '' };
  }

  const title = data.title || '🔔 Finanças Pro';
  const options = {
    body: data.body || 'Você tem uma nova notificação.',
    icon: data.icon || '/static/icons/icon-192.png',
    // FIX E02: Corrigido de icon-72.png (inexistente) para icon-192.png
    badge: '/static/icons/icon-192.png',
    vibrate: [200, 100, 200],
    data: {
      url: data.url || '/dashboard',
      dateOfArrival: Date.now(),
    },
    actions: [
      { action: 'open', title: 'Abrir App' },
      { action: 'dismiss', title: 'Dispensar' },
    ],
    requireInteraction: false,
    tag: data.tag || 'financas-pro-notification',
    renotify: true,
  };

  event.waitUntil(
    self.registration.showNotification(title, options)
  );
});

// Ao clicar na notificação
self.addEventListener('notificationclick', event => {
  event.notification.close();

  if (event.action === 'dismiss') return;

  const targetUrl = (event.notification.data && event.notification.data.url)
    ? event.notification.data.url
    : '/dashboard';

  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true })
      .then(clientList => {
        for (const client of clientList) {
          if (client.url.includes(self.location.origin) && 'focus' in client) {
            client.navigate(targetUrl);
            return client.focus();
          }
        }
        if (clients.openWindow) {
          return clients.openWindow(targetUrl);
        }
      })
  );
});

// Notificação fechada
self.addEventListener('notificationclose', event => {
  // Registro analítico opcional
});
