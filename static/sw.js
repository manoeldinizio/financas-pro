/* ================================================================
   SERVICE WORKER — FinançasPro v54-assist
   Estratégia Híbrida: 
     - Estáticos (CSS/JS/Imagens): Cache-First
     - Navegação (HTML/APIs): Network-First
   ================================================================ */

const CACHE_NAME = 'financas-pro-v54-assist';
const OFFLINE_URL = '/offline';

const DB_NAME = 'financas-offline-queue';
const STORE_NAME = 'pending-actions';
const OFFLINE_POST_PATTERNS = [
  '/lancamentos',
  '/lancar',
  '/api/lancar-texto/salvar',
  '/api/quick/lancar',
  '/transferencias',
  '/api/ocr/salvar',
  '/deletar_lancamento/'
];

function shouldQueueRequest(request) {
  if (!request || request.method !== 'POST') return false;
  try {
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return false;
    if (url.pathname.startsWith('/api/lancamento/') && url.pathname.endsWith('/editar')) return true;
    return OFFLINE_POST_PATTERNS.some(pattern => url.pathname.startsWith(pattern));
  } catch (_) {
    return false;
  }
}

async function parseRequestBody(request) {
  const contentType = request.headers.get('Content-Type') || 'application/json';
  if (contentType.includes('application/x-www-form-urlencoded')) {
    return { bodyType: 'form', data: await request.clone().text() };
  }
  if (contentType.includes('application/json')) {
    try {
      return { bodyType: 'json', data: await request.clone().json() };
    } catch (_) {
      return { bodyType: 'json', data: {} };
    }
  }
  try {
    return { bodyType: 'text', data: await request.clone().text() };
  } catch (_) {
    return { bodyType: 'json', data: {} };
  }
}

function openOfflineDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = e => {
      const db = e.target.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id', autoIncrement: true });
      }
    };
    req.onsuccess = e => resolve(e.target.result);
    req.onerror = () => reject(req.error);
  });
}

async function enqueueAction(action) {
  const db = await openOfflineDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).add({ ...action, createdAt: Date.now() });
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}

async function getQueuedActions() {
  const db = await openOfflineDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, 'readonly');
    const req = tx.objectStore(STORE_NAME).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}

async function deleteQueuedAction(id) {
  const db = await openOfflineDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).delete(id);
    tx.oncomplete = () => resolve(true);
    tx.onerror = () => reject(tx.error);
  });
}

async function syncOfflineQueue() {
  // BUG-SW-001 FIX: Busca token CSRF fresco antes de fazer replay,
  // evitando falhas 400 se o token da sessão tiver mudado desde o enqueue.
  let freshCsrfToken = '';
  try {
    const tokenResp = await fetch('/api/csrf-token', { credentials: 'same-origin' });
    if (tokenResp.ok) {
      const tokenData = await tokenResp.json();
      freshCsrfToken = tokenData.csrf_token || '';
    }
  } catch (_) { /* offline ainda — usa token salvo */ }

  const jobs = await getQueuedActions();
  for (const job of jobs) {
    try {
      const csrfToUse = freshCsrfToken || (job.headers && job.headers['X-CSRFToken']) || '';
      const contentType = (job.headers && job.headers['Content-Type']) || (job.bodyType === 'form' ? 'application/x-www-form-urlencoded' : 'application/json');
      const body = job.bodyType === 'form'
        ? String(job.data || '')
        : job.bodyType === 'text'
          ? String(job.data || '')
          : JSON.stringify(job.data || {});
      const resp = await fetch(job.url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': contentType,
          'X-CSRFToken': csrfToUse,
        },
        body,
      });
      if (resp.ok) await deleteQueuedAction(job.id);
    } catch (_) {}
  }
}

const PRECACHE_URLS = [
  '/offline',
  '/manifest.json',
  '/static/manifest-quick.json',
  '/lancar-rapido',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/icon-192-maskable.png',
];

// FIX: Lista de rotas que devem ser acessíveis offline (cache-first após primeiro acesso)
const OFFLINE_FALLBACK_ROUTES = [
  '/dashboard',
  '/lancamentos',
  '/orcamento',
  '/lancar',
  '/lancar-rapido',
];

// APIs com cache curto para o mini-app funcionar offline
const QUICK_API_CACHE = 'financas-quick-api-v1';
const QUICK_API_ROUTES = ['/api/quick/snapshot'];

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
// ── Cache rápido para API do mini-app (Network-First, 5min) ────────────────
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (!QUICK_API_ROUTES.some(r => url.pathname.startsWith(r))) return;
  event.respondWith((async () => {
    try {
      const resp = await fetch(event.request);
      if (resp.ok) {
        const cache = await caches.open(QUICK_API_CACHE);
        cache.put(event.request, resp.clone());
      }
      return resp;
    } catch {
      const cached = await caches.match(event.request);
      return cached || new Response(JSON.stringify({ok:false,offline:true}),
        {headers:{'Content-Type':'application/json'}});
    }
  })());
});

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

  // 1. API Calls e Formulários de Dinheiro
  if (shouldQueueRequest(request)) {
    event.respondWith((async () => {
      try {
        return await fetch(request.clone());
      } catch (_) {
        const parsedBody = await parseRequestBody(request);
        await enqueueAction({
          url: request.url,
          data: parsedBody.data,
          bodyType: parsedBody.bodyType,
          headers: {
            'Content-Type': request.headers.get('Content-Type') || 'application/json',
            'X-CSRFToken': request.headers.get('X-CSRFToken') || ''
          }
        });
        return new Response(JSON.stringify({ queued: true, message: 'Salvo offline. Sincronizando quando a conexão voltar.' }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' }
        });
      }
    })());
    return;
  }

  if (request.method !== 'GET' || url.pathname.startsWith('/api/') || url.pathname.includes('csrf')) {
    return;
  }

  // 2. Navegação de Páginas HTML (Tenta Rede, se falhar vai para "Aviso de Sem Internet")
  if (request.mode === 'navigate') {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      try {
        const response = await fetch(request);
        if (response && response.ok) {
          cache.put(request, response.clone());
        }
        return response;
      } catch (_) {
        const cachedPage = await cache.match(request);
        return cachedPage || caches.match(OFFLINE_URL);
      }
    })());
    return;
  }

  // 3. Ficheiros Estáticos (Ícones, Bibliotecas JS)
  if (url.pathname.startsWith('/static/') || url.pathname.endsWith('.js') ||
      url.pathname.endsWith('.css') || url.pathname.endsWith('.woff2') || url.pathname.endsWith('.png')) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const cached = await cache.match(request);
      const networkPromise = fetch(request).then(response => {
        if (response && response.status === 200) {
          cache.put(request, response.clone());
        }
        return response;
      }).catch(() => null);
      if (cached) {
        event.waitUntil(networkPromise);
        return cached;
      }
      return (await networkPromise) || new Response('', { status: 408 });
    })());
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

// ── FIX: Periodic Sync para manter o app ativo após reiniciar ────────────
self.addEventListener('periodicsync', event => {
  if (event.tag === 'fp-keep-alive') {
    event.waitUntil(
      self.clients.matchAll().then(clients => {
        if (clients.length === 0) {
          // App não está aberto — garante que o SW ainda está registrado
          return caches.open(CACHE_NAME);
        }
      })
    );
  }
});

// ── FIX: Message handler para forçar update do SW ────────────────────────
self.addEventListener('message', event => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
  if (event.data && event.data.type === 'KEEP_ALIVE') {
    event.ports[0] && event.ports[0].postMessage({ status: 'alive', version: CACHE_NAME });
  }
  if (event.data && event.data.type === 'SYNC_OFFLINE_QUEUE') {
    event.waitUntil(syncOfflineQueue());
  }
});


self.addEventListener('sync', event => {
  if (event.tag === 'financas-sync-pending') {
    event.waitUntil(syncOfflineQueue());
  }
});
