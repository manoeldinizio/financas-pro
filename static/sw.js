/* ================================================================
   SERVICE WORKER — FinançasPro v46 (Robusto e Confiável)
   Estratégia Híbrida: 
     - Estáticos (CSS/JS/Imagens): Cache-First
     - Navegação (HTML/APIs): Network-First
   ================================================================ */

const CACHE_NAME = 'financas-pro-v46-gold';
const OFFLINE_URL = '/offline';

const PRECACHE_URLS = [
  '/offline',
  '/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
];

// ── Instalação Segura ───────────────────────────────────────────
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async cache => {
      // Ignora falhas de ficheiros que possam faltar no deploy
      for (const url of PRECACHE_URLS) {
        try { await cache.add(url); } 
        catch (err) { console.warn('[FinançasPro SW] Falha não crítica no Precache:', url); }
      }
    })
  );
  self.skipWaiting(); // Força a ativação imediata (Ideal para PWA's)
});

// ── Limpeza de Lixo da Nuvem ──────────────────────────────────────
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
    )
  );
  self.clients.claim(); // Assume o controlo imediato das páginas
});

// ── O Cérebro (Fetch Interceptor) ─────────────────────────────────
self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);

  // Ignora chamadas estranhas, extensões do Chrome, ou iframes.
  if (!request.url.startsWith('http')) return;
  if (url.origin !== self.location.origin &&
      !url.hostname.includes('cdn.jsdelivr.net') &&
      !url.hostname.includes('fonts.googleapis.com') &&
      !url.hostname.includes('fonts.gstatic.com')) {
    return;
  }

  // 1. API Calls e Formulários de Dinheiro (SEMPRE REDE, NUNCA CACHE)
  if (request.method !== 'GET' || url.pathname.startsWith('/api/') || url.pathname.includes('csrf')) {
    return; // Passa direto para a internet real
  }

  // 2. Navegação de Páginas HTML (Tenta Rede, se falhar vai para "Aviso de Sem Internet")
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).catch(() => caches.match(OFFLINE_URL))
    );
    return;
  }

  // 3. Ficheiros Estáticos (Ícones, Bibliotecas JS)
  if (url.pathname.startsWith('/static/') || url.pathname.endsWith('.js') ||
      url.pathname.endsWith('.css') || url.pathname.endsWith('.woff2') || url.pathname.endsWith('.png')) {
    event.respondWith(
      caches.match(request).then(cached => {
        if (cached) return cached; // Resposta super rápida da memória
        return fetch(request).then(response => {
          if (response && response.status === 200) {
            const responseClone = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(request, responseClone));
          }
          return response;
        }).catch(() => new Response('', { status: 408 })); // Falha sem quebrar a app
      })
    );
    return;
  }
});

// ================================================================
// CENTRAL DE NOTIFICAÇÕES PUSH IN-NATIVAS
// ================================================================
self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } 
  catch { data = { title: 'FinançasPro', body: event.data ? event.data.text() : '' }; }

  const title = data.title || '🔔 Alerta Financeiro';
  const options = {
    body: data.body || 'Acesse a aplicação para rever o seu Orçamento.',
    icon: data.icon || '/static/icons/icon-192.png',
    badge: '/static/icons/icon-192.png',
    vibrate: [200, 100, 200],
    data: { url: data.url || '/dashboard', dateOfArrival: Date.now() },
    actions: [
      { action: 'open', title: 'Abrir Painel' },
      { action: 'dismiss', title: 'Dispensar Aviso' }
    ],
    requireInteraction: false,
    tag: data.tag || 'financas-pro-notification',
    renotify: true,
  };

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  if (event.action === 'dismiss') return;

  const targetUrl = (event.notification.data && event.notification.data.url) ? event.notification.data.url : '/dashboard';

  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clientList => {
      for (const client of clientList) {
        if (client.url.includes(self.location.origin) && 'focus' in client) {
          client.navigate(targetUrl);
          return client.focus();
        }
      }
      if (clients.openWindow) return clients.openWindow(targetUrl);
    })
  );
});