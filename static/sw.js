/* ================================================================
   SERVICE WORKER — FinançasPro v53-stable
   Estratégia Híbrida: 
     - Estáticos (CSS/JS/Imagens): Cache-First
     - Navegação (HTML/APIs): Network-First
   ================================================================ */

const CACHE_NAME = 'financas-pro-v53-stable';
const OFFLINE_URL = '/offline';

const DB_NAME = 'financas-offline-queue';
const STORE_NAME = 'pending-actions';
const OFFLINE_POST_PATTERNS = ['/lancamentos', '/lancar', '/api/lancar-texto/salvar', '/api/quick/lancar', '/transferencias', '/api/lancamento/', '/deletar_lancamento/'];


async function broadcastMessage(message) {
  const clientList = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  await Promise.all(clientList.map(client => client.postMessage(message)));
}

async function notifyQueueStatus() {
  try {
    const jobs = await getQueuedActions();
    await broadcastMessage({ type: 'QUEUE_STATUS', pendingCount: (jobs || []).length, items: (jobs || []).map(summarizeQueuedAction), version: CACHE_NAME });
  } catch (_) {}
}

function asMoneyLabel(value) {
  const num = Number(value || 0);
  if (!Number.isFinite(num) || !num) return '';
  return new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(num);
}

function summarizeQueuedAction(job) {
  try {
    const url = new URL(job.url, self.location.origin);
    const data = job.data || {};
    let badge = 'ação pendente';
    let title = 'Ação pendente';
    let detail = '';
    let amountLabel = '';

    if (url.pathname.startsWith('/api/quick/lancar') || url.pathname.startsWith('/lancamentos') || url.pathname.startsWith('/lancar') || url.pathname.startsWith('/api/lancar-texto/salvar')) {
      badge = 'novo lançamento';
      title = data.descricao || data.texto_original || 'Novo lançamento';
      detail = [data.meio_pagamento || data.tipo || 'Lançamento', data.data || ''].filter(Boolean).join(' • ');
      amountLabel = asMoneyLabel(data.valor ?? data.valor_reais);
    } else if (url.pathname.startsWith('/transferencias')) {
      badge = 'transferência';
      title = data.descricao || 'Transferência';
      detail = [data.data || '', data.id_conta_origem ? `origem ${data.id_conta_origem}` : '', data.id_conta_destino ? `destino ${data.id_conta_destino}` : ''].filter(Boolean).join(' • ');
      amountLabel = asMoneyLabel(data.valor ?? data.valor_reais);
    } else if (/\/api\/lancamento\/\d+\/editar/.test(url.pathname)) {
      badge = 'edição';
      title = data.descricao || 'Editar lançamento';
      detail = 'Alteração pendente de sincronização';
      amountLabel = asMoneyLabel(data.valor ?? data.valor_reais);
    } else if (/\/deletar_lancamento\/\d+/.test(url.pathname)) {
      badge = 'exclusão';
      title = 'Excluir lançamento';
      detail = 'Exclusão pendente de sincronização';
    }

    return {
      id: job.id,
      badge,
      title,
      detail,
      amountLabel,
      createdAt: job.createdAt || Date.now(),
    };
  } catch (_) {
    return {
      id: job.id,
      badge: 'ação pendente',
      title: 'Ação pendente',
      detail: '',
      amountLabel: '',
      createdAt: job.createdAt || Date.now(),
    };
  }
}

function shouldQueueRequest(request) {
  if (!request || request.method !== 'POST') return false;
  try {
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return false;
    return OFFLINE_POST_PATTERNS.some(pattern => url.pathname.startsWith(pattern));
  } catch (_) {
    return false;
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
    tx.oncomplete = async () => {
      await notifyQueueStatus();
      resolve(true);
    };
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
    tx.oncomplete = async () => {
      await notifyQueueStatus();
      resolve(true);
    };
    tx.onerror = () => reject(tx.error);
  });
}

async function syncOfflineQueue() {
  let freshCsrfToken = '';
  try {
    const tokenResp = await fetch('/api/csrf-token', { credentials: 'same-origin' });
    if (tokenResp.ok) {
      const tokenData = await tokenResp.json();
      freshCsrfToken = tokenData.csrf_token || '';
    }
  } catch (_) {}

  const jobs = await getQueuedActions();
  for (const job of jobs) {
    try {
      const headers = new Headers(job.headers || {});
      const csrfToUse = freshCsrfToken || headers.get('X-CSRFToken') || '';
      if (csrfToUse) headers.set('X-CSRFToken', csrfToUse);
      let body = null;
      const contentType = headers.get('Content-Type') || 'application/json';
      if (job.bodyMode === 'form') {
        body = typeof job.rawBody === 'string' ? job.rawBody : new URLSearchParams(job.data || {}).toString();
        // FIX: Update csrf_token in form body with fresh token when replaying
        if (csrfToUse && body) {
          const params = new URLSearchParams(body);
          params.set('csrf_token', csrfToUse);
          body = params.toString();
        }
      } else if (job.bodyMode === 'text') {
        body = typeof job.rawBody === 'string' ? job.rawBody : '';
      } else {
        body = JSON.stringify(job.data || {});
      }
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
  await notifyQueueStatus();
}

const PRECACHE_URLS = [
  '/offline',
  '/manifest.json',
  '/static/manifest-quick.json',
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
const QUICK_API_CACHE = 'financas-quick-api-v2';
const QUICK_API_ROUTES = ['/api/quick/snapshot'];

const LOGIN_PATH_HINTS = ['/login', '/entrar', '/auth'];

function shouldCacheNavigationResponse(request, response) {
  if (!response || !response.ok) return false;
  try {
    const finalUrl = new URL(response.url || request.url);
    if (finalUrl.origin !== self.location.origin) return false;
    if (response.redirected && LOGIN_PATH_HINTS.some(h => finalUrl.pathname.startsWith(h))) return false;
    return true;
  } catch (_) {
    return false;
  }
}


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
  event.waitUntil((async () => {
    const keepCaches = new Set([CACHE_NAME, QUICK_API_CACHE]);
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => !keepCaches.has(k)).map(k => caches.delete(k)));
    await self.clients.claim();
    await notifyQueueStatus();
  })());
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
        const contentType = request.headers.get('Content-Type') || 'application/json';
        let data = {};
        let rawBody = '';
        let bodyMode = 'json';
        try {
          if (contentType.includes('application/json')) {
            data = await request.clone().json();
            rawBody = JSON.stringify(data || {});
            bodyMode = 'json';
          } else if (contentType.includes('application/x-www-form-urlencoded')) {
            rawBody = await request.clone().text();
            data = Object.fromEntries(new URLSearchParams(rawBody).entries());
            bodyMode = 'form';
          } else {
            rawBody = await request.clone().text();
            bodyMode = 'text';
          }
        } catch (_) {}
        await enqueueAction({
          url: request.url,
          data,
          rawBody,
          bodyMode,
          headers: {
            'Content-Type': contentType,
            'X-CSRFToken': request.headers.get('X-CSRFToken') || ''
          }
        });
        return new Response(JSON.stringify({ queued: true, ok: true, message: 'Salvo offline. Sincronizando quando a conexão voltar.' }), {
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
        if (shouldCacheNavigationResponse(request, response)) {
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
  if (event.data && event.data.type === 'GET_QUEUE_STATUS') {
    event.waitUntil((async () => {
      const jobs = await getQueuedActions().catch(() => []);
      event.ports[0] && event.ports[0].postMessage({ type: 'QUEUE_STATUS', pendingCount: (jobs || []).length, items: (jobs || []).map(summarizeQueuedAction), version: CACHE_NAME });
    })());
  }
  if (event.data && event.data.type === 'REMOVE_QUEUE_ITEM') {
    event.waitUntil((async () => {
      try {
        await deleteQueuedAction(Number(event.data.id));
        const jobs = await getQueuedActions().catch(() => []);
        event.ports[0] && event.ports[0].postMessage({ ok: true, pendingCount: (jobs || []).length, items: (jobs || []).map(summarizeQueuedAction) });
      } catch (err) {
        event.ports[0] && event.ports[0].postMessage({ ok: false, error: err && err.message ? err.message : 'Erro ao remover item da fila.' });
      }
    })());
  }
});


self.addEventListener('sync', event => {
  if (event.tag === 'financas-sync-pending') {
    event.waitUntil(syncOfflineQueue());
  }
});
