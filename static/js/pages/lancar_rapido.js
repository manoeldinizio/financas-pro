/* static/js/pages/lancar_rapido.js
   Lógica do lançamento rápido / PWA.
   Dados do servidor (CSRF, CATS_RAW, SUBS_MAP, CONTAS, CARTOES)
   são injetados pelo template via <script id="fp-data-lancar-rapido">.
*/

// ── Estado ────────────────────────────────────────────────────────────────────
let tipoAtual = 'gasto';
let catSel    = null;
let meioSel   = 'dinheiro';
let snapshot  = null;
let iaTimer   = null;
let assistMode = 'lancar';
let assistHistory = [];
let assistPreview = null;
let assistDraft = null;
let assistBusy = false;
const ASSIST_STORAGE_KEY = 'fp_pwa_assistente_v5';
const ASSIST_ONBOARD_KEY = 'fp_pwa_assistente_onboard_v1';
const LOGIN_HINTS = ['/login', '/entrar', '/auth'];
const IS_PWA = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
let swRefreshTriggered = false;
let restoredAssistTab = null;
let runtimeBannerState = null;
let pendingQueueCount = 0;
let pendingQueueOnlineAt = 0;
let pendingQueueItems = [];

// ── Utils ─────────────────────────────────────────────────────────────────────
const brlFmt = v => {
  const n = Math.abs(parseFloat(v)||0);
  return n.toFixed(2).replace('.',',').replace(/\B(?=(\d{3})+(?!\d))/g,'.');
};
const brl  = v => 'R$ ' + brlFmt(v);
const brlS = v => brlFmt(v);
const brlR = v => 'R$ ' + brlFmt(v);
const escHtml = (txt='') => String(txt).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
const nl2br = (txt='') => escHtml(txt).replace(/\n/g, '<br>');

function formatPendingTime(ts) {
  if (!ts) return 'agora';
  const date = new Date(ts);
  const now = new Date();
  const diffMin = Math.max(0, Math.round((now - date) / 60000));
  if (diffMin < 1) return 'agora';
  if (diffMin < 60) return `há ${diffMin} min`;
  const sameDay = date.toDateString() === now.toDateString();
  if (sameDay) return `às ${date.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}`;
  return date.toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function getPendingSectionEls() {
  return {
    wrap: document.getElementById('hoje-pendentes-wrap'),
    list: document.getElementById('hoje-pendentes-lista'),
  };
}

function renderPendingQueueSection() {
  const els = getPendingSectionEls();
  if (!els.wrap || !els.list) return;
  const items = Array.isArray(pendingQueueItems) ? pendingQueueItems : [];
  if (!items.length) {
    els.wrap.hidden = true;
    els.list.innerHTML = '';
    return;
  }
  els.wrap.hidden = false;
  els.list.innerHTML = items.map(item => {
    const detail = item.detail ? `<div class="pending-sync-detail">${escHtml(item.detail)}</div>` : '';
    const amount = item.amountLabel ? `<div class="pending-sync-amount">${escHtml(item.amountLabel)}</div>` : '';
    const badge = item.badge ? `<span class="pending-sync-badge"><i class="bi bi-cloud-arrow-up"></i>${escHtml(item.badge)}</span>` : '';
    return `
      <div class="pending-sync-item">
        <div class="pending-sync-top">
          <div class="pending-sync-main">
            ${badge}
            <div class="pending-sync-title">${escHtml(item.title || 'Ação pendente')}</div>
            ${detail}
          </div>
          ${amount}
        </div>
        <div class="pending-sync-meta">
          <span><i class="bi bi-clock-history"></i>${formatPendingTime(item.createdAt)}</span>
          <span><i class="bi bi-arrow-repeat"></i>Aguardando conexão com o servidor</span>
        </div>
        <div class="pending-sync-actions">
          <button class="pending-sync-btn warn" type="button" onclick="removerPendenteOffline(${Number(item.id || 0)})"><i class="bi bi-trash3"></i>Remover da fila</button>
        </div>
      </div>`;
  }).join('');
}

function postMessageToSw(type, payload={}) {
  return new Promise((resolve, reject) => {
    if (!('serviceWorker' in navigator)) return reject(new Error('Service worker indisponível.'));
    const controller = navigator.serviceWorker.controller;
    if (!controller) return reject(new Error('Service worker indisponível.'));
    const channel = new MessageChannel();
    const timer = setTimeout(() => reject(new Error('Tempo esgotado ao falar com o PWA.')), 2000);
    channel.port1.onmessage = (event) => {
      clearTimeout(timer);
      resolve(event.data || {});
    };
    try {
      controller.postMessage({ type, ...payload }, [channel.port2]);
    } catch (err) {
      clearTimeout(timer);
      reject(err);
    }
  });
}

async function removerPendenteOffline(id) {
  if (!id) return;
  if (!confirm('Remover esta ação da fila offline? Ela não será sincronizada depois.')) return;
  try {
    const resp = await postMessageToSw('REMOVE_QUEUE_ITEM', { id });
    if (resp && resp.ok) {
      showToast('Ação removida da fila offline.', 'success');
      refreshOfflineQueueStatus({ silent: true });
      return;
    }
    throw new Error(resp && resp.error ? resp.error : 'Não foi possível remover a ação.');
  } catch (err) {
    showToast(handleRequestError(err, 'Não foi possível remover a ação da fila offline.'), 'danger');
  }
}

function getRuntimeBannerEls() {
  return {
    root: document.getElementById('runtime-banner'),
    text: document.getElementById('runtime-banner-text'),
    primary: document.getElementById('runtime-banner-primary'),
    secondary: document.getElementById('runtime-banner-secondary'),
  };
}

function hideRuntimeBanner(force=false) {
  const els = getRuntimeBannerEls();
  if (!els.root) return;
  if (!force && runtimeBannerState && runtimeBannerState.sticky) return;
  runtimeBannerState = null;
  els.root.className = 'runtime-banner';
  els.root.hidden = true;
  if (els.text) els.text.textContent = '';
  if (els.primary) {
    els.primary.hidden = true;
    els.primary.onclick = null;
    els.primary.textContent = '';
  }
  if (els.secondary) {
    els.secondary.hidden = true;
    els.secondary.onclick = null;
    els.secondary.textContent = '';
  }
}

function showRuntimeBanner(kind, message, options={}) {
  const els = getRuntimeBannerEls();
  if (!els.root || !els.text) return;
  runtimeBannerState = { kind, sticky: Boolean(options.sticky) };
  els.root.hidden = false;
  els.root.className = `runtime-banner show ${kind || ''}`.trim();
  els.text.textContent = message || '';

  const bindBtn = (el, cfg) => {
    if (!el) return;
    if (!cfg || !cfg.label) {
      el.hidden = true;
      el.onclick = null;
      el.textContent = '';
      return;
    }
    el.hidden = false;
    el.textContent = cfg.label;
    el.onclick = () => {
      try { cfg.onClick && cfg.onClick(); } catch (_) {}
    };
  };

  bindBtn(els.primary, options.primary);
  bindBtn(els.secondary, options.secondary);
}


function getOfflineQueueEls() {
  return {
    root: document.getElementById('offline-queue-bar'),
    text: document.getElementById('offline-queue-text'),
    sync: document.getElementById('offline-queue-sync'),
    refresh: document.getElementById('offline-queue-refresh'),
  };
}

function renderOfflineQueueBar() {
  const els = getOfflineQueueEls();
  if (!els.root || !els.text) return;
  if (!pendingQueueCount) {
    els.root.hidden = true;
    els.root.classList.remove('show');
    if (els.refresh) els.refresh.hidden = true;
    renderPendingQueueSection();
    return;
  }
  const online = navigator.onLine;
  const plural = pendingQueueCount > 1 ? 'ações pendentes' : 'ação pendente';
  els.root.hidden = false;
  els.root.classList.add('show');
  els.text.textContent = online
    ? `${pendingQueueCount} ${plural} aguardando sincronização com o servidor.`
    : `${pendingQueueCount} ${plural} guardada${pendingQueueCount > 1 ? 's' : ''} offline. Elas serão enviadas quando a conexão voltar.`;
  if (els.sync) {
    els.sync.disabled = !online;
    els.sync.textContent = online ? 'Sincronizar agora' : 'Aguardando conexão';
  }
  if (els.refresh) {
    const showRefresh = online && pendingQueueOnlineAt > 0;
    els.refresh.hidden = !showRefresh;
  }
}

function updatePendingQueueState(count, options={}) {
  const prev = pendingQueueCount;
  if (Array.isArray(options.items)) pendingQueueItems = options.items;
  else if (Number(count || 0) === 0) pendingQueueItems = [];
  pendingQueueCount = Math.max(0, Number(count || 0));
  if (pendingQueueCount > 0 && navigator.onLine) {
    pendingQueueOnlineAt = Date.now();
  }
  if (pendingQueueCount === 0 && prev > 0) {
    pendingQueueOnlineAt = 0;
    if (!options.silent) {
      showToast('Fila offline sincronizada ✓', 'success');
      if (document.visibilityState === 'visible') {
        snapshot = null;
        carregarSnapshot(document.querySelector('.aba.active')?.id?.replace('aba-','') || 'hoje');
      }
    }
  }
  renderOfflineQueueBar();
  renderPendingQueueSection();
}

function getQueueStatusFromSw() {
  return new Promise((resolve) => {
    if (!('serviceWorker' in navigator)) return resolve({ pendingCount: 0 });
    const controller = navigator.serviceWorker.controller;
    if (!controller) return resolve({ pendingCount: 0 });
    const channel = new MessageChannel();
    const timer = setTimeout(() => resolve({ pendingCount: pendingQueueCount }), 1200);
    channel.port1.onmessage = (event) => {
      clearTimeout(timer);
      resolve(event.data || { pendingCount: 0 });
    };
    try {
      controller.postMessage({ type: 'GET_QUEUE_STATUS' }, [channel.port2]);
    } catch (_) {
      clearTimeout(timer);
      resolve({ pendingCount: pendingQueueCount });
    }
  });
}

async function refreshOfflineQueueStatus(options={}) {
  try {
    const data = await getQueueStatusFromSw();
    if (typeof data.pendingCount === 'number') {
      updatePendingQueueState(data.pendingCount, { ...options, items: Array.isArray(data.items) ? data.items : undefined });
    }
  } catch (_) {}
}

function sincronizarFilaOffline() {
  if (!navigator.onLine) {
    updateConnectionBanner();
    renderOfflineQueueBar();
    return;
  }
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.ready.then(reg => {
    try {
      if (reg.sync && reg.sync.register) reg.sync.register('financas-sync-pending').catch(() => {});
      if (reg.active) reg.active.postMessage({ type: 'SYNC_OFFLINE_QUEUE' });
    } catch (_) {}
    showToast('Tentando sincronizar a fila offline…', 'success');
    setTimeout(() => refreshOfflineQueueStatus({ silent: true }), 900);
    setTimeout(() => refreshOfflineQueueStatus({ silent: true }), 2200);
  }).catch(() => {});
}

function atualizarResumoPwa() {
  snapshot = null;
  carregarSnapshot(document.querySelector('.aba.active')?.id?.replace('aba-','') || 'hoje');
}

function looksLikeLoginResponse(resp, text='') {
  try {
    const finalUrl = new URL(resp.url || window.location.href, window.location.origin);
    if (LOGIN_HINTS.some(h => finalUrl.pathname.startsWith(h))) return true;
  } catch (_) {}
  const sample = String(text || '').slice(0, 2500).toLowerCase();
  return sample.includes('type="password"') || sample.includes("type='password'") || sample.includes('name="password"') || sample.includes('name="senha"') || sample.includes('entrar') && sample.includes('<form');
}

function markSessionExpired(message='Sua sessão expirou. Entre novamente para continuar.') {
  showRuntimeBanner('error', message, {
    sticky: true,
    primary: {
      label: 'Entrar novamente',
      onClick: () => {
        const next = encodeURIComponent(window.location.pathname + window.location.search + window.location.hash);
        window.location.href = `/login?next=${next}`;
      }
    },
    secondary: {
      label: 'Fechar',
      onClick: () => hideRuntimeBanner(true)
    }
  });
}

function updateConnectionBanner() {
  if (!navigator.onLine) {
    showRuntimeBanner('warning', 'Você está offline. O PWA continua abrindo, mas algumas ações vão depender do cache ou da fila offline.', {
      primary: { label: 'Entendi', onClick: () => hideRuntimeBanner(true) }
    });
    return;
  }
  if (runtimeBannerState && runtimeBannerState.kind === 'warning') hideRuntimeBanner(true);
  renderOfflineQueueBar();
}

async function readResponsePayload(resp, fallbackMessage='Resposta inesperada do servidor.') {
  // BUG-027 FIX: Se resp já é um plain object (retorno de fpFetchJSON), trata direto.
  if (resp && typeof resp === 'object' && !resp.headers && typeof resp.json !== 'function') {
    if (resp._fpError) {
      throw new Error(resp.erro || resp.error || fallbackMessage);
    }
    return { kind: 'json', data: resp };
  }
  // BUG-030 FIX: fpFetch retorna fake Response com _fpError em caso de falha de rede
  if (resp && resp._fpError) {
    throw new Error(resp.error || fallbackMessage);
  }
  // Se é um Response real (vindo de fpFetch)
  const contentType = (resp.headers && typeof resp.headers.get === 'function')
    ? (resp.headers.get('content-type') || '').toLowerCase()
    : '';
  if (contentType.includes('application/json')) {
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 401 || resp.status === 403) {
      markSessionExpired(data.error || data.erro || 'Sua sessão expirou. Entre novamente para continuar.');
      throw new Error(data.error || data.erro || 'Sua sessão expirou. Entre novamente para continuar.');
    }
    return { kind: 'json', data };
  }
  const text = await resp.text().catch(() => '');
  if (resp.status === 401 || resp.status === 403 || looksLikeLoginResponse(resp, text)) {
    markSessionExpired('Sua sessão expirou. Entre novamente para continuar.');
    throw new Error('Sua sessão expirou. Entre novamente para continuar.');
  }
  return { kind: 'text', text };
}

async function getJsonOrThrow(resp, fallbackMessage='Não foi possível concluir a operação.') {
  // BUG-027 FIX: Se resp já é plain object do fpFetchJSON, retorna direto
  if (resp && typeof resp === 'object' && !resp.headers && typeof resp.json !== 'function') {
    if (resp._fpError) {
      throw new Error(resp.erro || resp.error || fallbackMessage);
    }
    return resp;
  }
  const payload = await readResponsePayload(resp, fallbackMessage);
  if (payload.kind !== 'json') {
    throw new Error(fallbackMessage);
  }
  return payload.data || {};
}

function handleRequestError(err, fallbackMessage='Erro ao processar a solicitação.') {
  if (!navigator.onLine) {
    updateConnectionBanner();
    return 'Você está offline no momento. Tente novamente quando a conexão voltar.';
  }
  return err?.message || fallbackMessage;
}

function markAssistOnboardingSeen() {
  try { localStorage.setItem(ASSIST_ONBOARD_KEY, '1'); } catch (_) {}
}

function assistOnboardingAlreadySeen() {
  try {
    return localStorage.getItem(ASSIST_ONBOARD_KEY) === '1';
  } catch (_) {
    return false;
  }
}

function shouldCompactAssistGuidance() {
  return true;
}

function refreshAssistGuidance() {
  const introText = document.getElementById('assist-intro-text');
  const introBadge = document.getElementById('assist-intro-badge');
  const helper = document.getElementById('assist-helper');
  if (introText) introText.hidden = true;
  if (introBadge) introBadge.hidden = true;
  if (helper) helper.hidden = true;
}

function dismissAssistOnboarding() {
  markAssistOnboardingSeen();
  document.getElementById('assist-onboarding')?.setAttribute('hidden', 'hidden');
  refreshAssistGuidance();
}

function showAssistOnboarding(force=false) {
  const card = document.getElementById('assist-onboarding');
  if (!card) return;
  if (force) {
    card.hidden = false;
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    return;
  }
  card.hidden = true;
  refreshAssistGuidance();
}

function initAssistOnboarding() {
  document.getElementById('assist-onboarding')?.setAttribute('hidden', 'hidden');
  refreshAssistGuidance();
}

function saveAssistState() {
  refreshAssistGuidance();
  try {
    const payload = {
      mode: assistMode,
      history: assistHistory.slice(-8),
      preview: assistPreview,
      draft: assistDraft,
      input: document.getElementById('assist-input')?.value || '',
      activeTab: document.querySelector('.aba.active')?.id?.replace('aba-','') || 'lancar',
      updatedAt: Date.now(),
    };
    sessionStorage.setItem(ASSIST_STORAGE_KEY, JSON.stringify(payload));
  } catch (_) {}
}

function clearPersistedAssistState() {
  try { sessionStorage.removeItem(ASSIST_STORAGE_KEY); } catch (_) {}
}

function restoreAssistState() {
  try {
    const raw = sessionStorage.getItem(ASSIST_STORAGE_KEY);
    if (!raw) return;
    const payload = JSON.parse(raw);
    if (!payload || typeof payload !== 'object') return;
    assistMode = payload.mode === 'perguntar' ? 'perguntar' : 'lancar';
    assistHistory = Array.isArray(payload.history) ? payload.history : [];
    restoredAssistTab = ['lancar','assistente','hoje','mes'].includes(payload.activeTab) ? payload.activeTab : null;
    if (document.getElementById('assist-input') && payload.input) {
      document.getElementById('assist-input').value = payload.input;
    }
    if (payload.preview) {
      assistPreview = payload.preview;
      assistDraft = payload.draft || null;
    }
  } catch (_) {}
}

function showToast(msg, tipo='') {
  const t = document.getElementById('quick-toast');
  t.textContent = msg;
  t.className = 'show' + (tipo?' '+tipo:'');
  clearTimeout(t._t);
  t._t = setTimeout(()=>{ t.className=''; }, 2800);
}
const hj = () => new Date().toISOString().slice(0,10);
const parseMoneyInput = (raw) => {
  const txt = String(raw || '').trim();
  if (!txt) return 0;
  const clean = txt.replace(/[^\d,.-]/g, '');
  if (clean.includes(',')) return parseFloat(clean.replace(/\./g,'').replace(',', '.')) || 0;
  return parseFloat(clean) || 0;
};
const formatMoneyDigits = (digits) => {
  const nums = String(digits || '').replace(/\D/g, '');
  const cents = nums ? parseInt(nums, 10) : 0;
  const value = cents / 100;

  // Try toLocaleString first, fallback to manual formatting
  try {
    const formatted = value.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (formatted && formatted.length > 0) return formatted;
  } catch (e) {
    console.warn('toLocaleString failed, using fallback');
  }

  // Fallback: manual formatting
  const intPart = Math.floor(value);
  const decPart = Math.round((value - intPart) * 100).toString().padStart(2, '0');
  const intFormatted = intPart.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  return intFormatted + ',' + decPart;
};
function bindMoneyMask(id) {
  const el = document.getElementById(id);
  if (!el) return;
  el.addEventListener('input', () => {
    const start = el.selectionStart;
    el.value = formatMoneyDigits(el.value);
    try { el.setSelectionRange(el.value.length, el.value.length); } catch(e) {}
  });
  el.addEventListener('focus', () => {
    if (!el.value.trim()) el.value = '0,00';
  });
  el.addEventListener('blur', () => {
    if (!el.value.trim()) el.value = '';
  });
}

// ── Tipo ──────────────────────────────────────────────────────────────────────
function setTipo(tipo) {
  tipoAtual = tipo;
  const chips = {gasto:'chip-gasto',receita:'chip-receita',parcelado:'chip-parcelado',assinatura:'chip-assinatura',transferencia:'chip-transferencia'};
  Object.entries(chips).forEach(([t,id])=>{
    const el = document.getElementById(id);
    if(el) el.className = 'tipo-chip' + (t===tipo?' active-'+t:'');
  });
  const isTrf = tipo === 'transferencia';
  document.getElementById('form-padrao').style.display      = isTrf ? 'none' : 'block';
  document.getElementById('form-transferencia').style.display = isTrf ? 'block' : 'none';
  document.getElementById('row-parcelas').style.display     = tipo==='parcelado'    ? 'block' : 'none';
  document.getElementById('row-assinatura').style.display   = tipo==='assinatura'   ? 'block' : 'none';
  if(!isTrf) {
    renderCatChips();
    restaurarMeio();
  }
  document.getElementById('sheet-scroll').scrollTop = 0;
}

// ── Categoria chips ───────────────────────────────────────────────────────────
function renderCatChips() {
  const tf = tipoAtual==='receita' ? 'Receita' : 'Despesa';
  const cats = CATS_RAW.filter(c=>c.tipo===tf);
  const wrap = document.getElementById('cat-chips');
  let html = '';
  cats.slice(0,12).forEach(c => {
    html += `<div class="cat-chip${catSel===c.id?' sel':''}" onclick="selCat(${c.id},this)">${c.nome}</div>`;
  });
  if(cats.length>12) html += `<div class="cat-chip ver-todas" onclick="abrirSelectCat()"><i class="bi bi-grid"></i> Ver todas</div>`;
  wrap.innerHTML = html;
  const sel = document.getElementById('quick-cat-select');
  Array.from(sel.options).forEach(o=>{ if(!o.value) return; o.style.display=(o.dataset.tipo===tf||!o.dataset.tipo)?'':'none'; });
}

function selCat(id, el) {
  iaAutoApplied = false;
  catSel = id;
  document.querySelectorAll('#cat-chips .cat-chip').forEach(c=>c.classList.remove('sel'));
  el.classList.add('sel');
  document.getElementById('quick-cat-select').value = id;
  carregarSubs(id);
}
function onSelectCat(val) {
  iaAutoApplied = false;
  catSel = val ? parseInt(val) : null;
  renderCatChips();
  if(catSel) carregarSubs(catSel);
}
function abrirSelectCat() {
  const s = document.getElementById('quick-cat-select');
  s.style.display='block'; s.focus();
  s.addEventListener('change', function h(){ onSelectCat(s.value); s.style.display='none'; s.removeEventListener('change',h); },{once:true});
}
function carregarSubs(catId) {
  const sel = document.getElementById('quick-sub');
  sel.innerHTML = '<option value="">Nenhuma</option>';
  (SUBS_MAP[catId]||[]).forEach(s=>{ const o=document.createElement('option'); o.value=s.id; o.textContent=s.nome; sel.appendChild(o); });
}

// ── Meio ──────────────────────────────────────────────────────────────────────
function storageKeyMeio(tipo) {
  return `fp_quick_meio_${tipo}`;
}

function normalizarMeioLegado(val, tipo) {
  const bruto = String(val || '').trim();
  if (!bruto) return '';
  if (bruto === 'debito') return CONTAS.length ? `conta_${CONTAS[0].id}` : 'dinheiro';
  if (bruto === 'pix' && CONTAS.length && tipo !== 'parcelado') return `pix_${CONTAS[0].id}`;
  return bruto;
}

function getMeioConfig(tipo) {
  const contas = CONTAS.map(c => ({ value: `conta_${c.id}`, label: c.nome }));
  const pixPorConta = CONTAS.map(c => ({ value: `pix_${c.id}`, label: `Pix — ${c.nome}` }));
  const cartoes = CARTOES.map(c => ({ value: `cartao_${c.id}`, label: c.nome }));

  if (tipo === 'receita') {
    return {
      label: 'Como recebeu',
      hint: 'Escolha onde a receita entrou.',
      options: [
        { value: 'dinheiro', label: 'Dinheiro' },
        ...contas,
        ...pixPorConta,
        ...(CONTAS.length ? [] : [{ value: 'pix', label: 'Pix' }]),
      ],
      empty: 'Cadastre uma conta para escolher a entrada da receita com mais precisão.'
    };
  }
  if (tipo === 'parcelado') {
    return {
      label: 'Cartão da compra',
      hint: 'Compra parcelada precisa sair de um cartão.',
      options: cartoes,
      empty: 'Cadastre um cartão para lançar compras parceladas.'
    };
  }
  if (tipo === 'assinatura') {
    return {
      label: 'Cobrado em',
      hint: 'Selecione a origem da cobrança recorrente.',
      options: [
        { value: 'dinheiro', label: 'Dinheiro' },
        ...contas,
        ...pixPorConta,
        ...(CONTAS.length ? [] : [{ value: 'pix', label: 'Pix' }]),
        ...cartoes,
      ],
      empty: 'Cadastre contas ou cartões para definir a cobrança recorrente.'
    };
  }
  return {
    label: 'Como pagou',
    hint: 'Selecione a origem financeira da saída.',
    options: [
      { value: 'dinheiro', label: 'Dinheiro' },
      ...contas,
      ...pixPorConta,
      ...(CONTAS.length ? [] : [{ value: 'pix', label: 'Pix' }]),
      ...cartoes,
    ],
    empty: 'Cadastre contas ou cartões para liberar mais opções.'
  };
}

function renderMeios() {
  const cfg = getMeioConfig(tipoAtual);
  const wrap = document.getElementById('meio-chips');
  const lbl = document.getElementById('quick-meio-lbl');
  const hint = document.getElementById('quick-meio-hint');
  if (lbl) lbl.textContent = cfg.label;
  if (hint) hint.textContent = cfg.hint;

  if (!cfg.options.length) {
    wrap.innerHTML = `<div class="empty-st" style="margin:0;width:100%;font-size:.8rem;"><i class="bi bi-wallet2"></i><p>${cfg.empty}</p></div>`;
    meioSel = '';
    return;
  }

  const salvo = normalizarMeioLegado(localStorage.getItem(storageKeyMeio(tipoAtual)), tipoAtual);
  if (!cfg.options.some(o => o.value === meioSel)) {
    meioSel = cfg.options.some(o => o.value === salvo) ? salvo : cfg.options[0].value;
  }

  wrap.innerHTML = cfg.options.map(opt => `
    <div class="meio-chip${meioSel===opt.value?' sel':''}" data-val="${opt.value}" onclick="setMeio('${opt.value}',this)">${opt.label}</div>
  `).join('');
}

function setMeio(val, el) {
  meioSel = val;
  localStorage.setItem(storageKeyMeio(tipoAtual), val);
  document.querySelectorAll('.meio-chip').forEach(c=>c.classList.remove('sel'));
  if(el) el.classList.add('sel');
}

function restaurarMeio() {
  const cfg = getMeioConfig(tipoAtual);
  const salvo = normalizarMeioLegado(localStorage.getItem(storageKeyMeio(tipoAtual)), tipoAtual);
  meioSel = cfg.options.some(o => o.value === salvo) ? salvo : (cfg.options[0]?.value || '');
  renderMeios();
}

// ── Mais opções ───────────────────────────────────────────────────────────────
let maisAberto = false;
function toggleMais() {
  maisAberto = !maisAberto;
  document.getElementById('mais-body').style.display = maisAberto ? 'block' : 'none';
  document.getElementById('mais-icon').className = maisAberto ? 'bi bi-chevron-up' : 'bi bi-chevron-down';
}

// ── IA — categorização em cascata: regras → histórico → Gemini ───────────────
let iaSugCatId = null; // guarda o id sugerido para aceitarIA()
let iaSugSubId = null; // guarda a subcategoria sugerida para aceitarIA()
let iaAutoApplied = false;

function isCategoriaCompativelComTipo(catId, tipo = tipoAtual) {
  const tipoCat = String(getCategoriaTipo(catId) || '').trim().toLowerCase();
  if (!tipoCat) return true;
  const esperaReceita = tipo === 'receita';
  return esperaReceita ? tipoCat === 'receita' : tipoCat !== 'receita';
}

function preencherCategoriaESubcategoria(catId, subId = null, { manual = false } = {}) {
  if (!catId) return false;
  if (!isCategoriaCompativelComTipo(catId)) return false;
  catSel = Number(catId);
  renderCatChips();
  const catSelect = document.getElementById('quick-cat-select');
  if (catSelect) catSelect.value = String(catId);
  carregarSubs(catId);
  const subSelEl = document.getElementById('quick-sub');
  if (subSelEl) {
    const desired = subId ? String(subId) : '';
    const exists = Array.from(subSelEl.options || []).some(opt => String(opt.value) === desired);
    subSelEl.value = exists ? desired : '';
  }
  iaAutoApplied = !manual;
  return true;
}

function exibirSugestaoIA(label, { autoApplied = false } = {}) {
  const chip = document.getElementById('ia-chip');
  const nomeEl = document.getElementById('ia-nome');
  if (!chip || !nomeEl) return;
  nomeEl.textContent = autoApplied ? `IA aplicada: ${label}` : label;
  chip.classList.add('show');
}

function limparSugestaoIA() {
  iaSugCatId = null;
  iaSugSubId = null;
  iaAutoApplied = false;
  const chip = document.getElementById('ia-chip');
  if (chip) chip.classList.remove('show');
}

async function sugerirIA(desc) {
  const chip = document.getElementById('ia-chip');
  const nomeEl = document.getElementById('ia-nome');
  if(!desc || desc.length < 3) {
    if (chip) chip.classList.remove('show');
    return;
  }

  const valor = parseMoneyInput(document.getElementById('quick-valor').value||0)||0;

  const aplicarSugestao = (catId, subId, label, { source = '' } = {}) => {
    if (!catId || !label) return false;
    if (!isCategoriaCompativelComTipo(catId)) {
      limparSugestaoIA();
      return false;
    }
    iaSugCatId = Number(catId);
    iaSugSubId = subId ? Number(subId) : null;
    const jaTemManual = Boolean(catSel) && !iaAutoApplied && Number(catSel) !== Number(catId);
    const applied = !jaTemManual && preencherCategoriaESubcategoria(iaSugCatId, iaSugSubId);
    const prefixo = source ? `${source} · ` : '';
    exibirSugestaoIA(prefixo + label, { autoApplied: applied });
    return applied;
  };

  try {
    // 1ª cascata: regras manuais + histórico (rápido, sem IA)
    const params = new URLSearchParams({descricao: desc, valor: valor.toFixed(2), tipo_lancamento: tipoAtual});
    const d1 = await fpFetchJSON('/api/sugerir_categoria?' + params, {credentials:'same-origin'});
    if(d1 && d1.ok) {
      if(d1.id_categoria && d1.nome_categoria) {
        const src = d1.confianca === 1.0 ? 'Regras' : 'Histórico';
        if (aplicarSugestao(d1.id_categoria, d1.id_subcategoria || null, d1.trilha_categoria || d1.nome_categoria, { source: src })) {
          return;
        }
      }
    }
  } catch(e) {}

  try {
    // 2ª cascata: IA Gemini (só se habilitada no servidor)
    const d2 = await fpFetchJSON('/api/ia/categorizar-lote', {
      method:'POST',
      headers:{'Content-Type':'application/json','X-CSRFToken':CSRF},
      credentials:'same-origin',
      body: JSON.stringify({descricao_avulsa: desc, valor: valor, tipo_lancamento: tipoAtual})
    });
    if(d2 && d2.ok) {
      const sug = (d2.sugestoes||[])[0];
      if(sug && sug.id_categoria && sug.cat_nome) {
        if (aplicarSugestao(sug.id_categoria, sug.id_subcategoria || null, sug.trilha_categoria || sug.cat_nome, { source: 'IA' })) {
          return;
        }
      }
    }
  } catch(e) {}

  limparSugestaoIA();
}

function aceitarIA() {
  if(!iaSugCatId) {
    const chip = document.getElementById('ia-chip');
    if (chip) chip.classList.remove('show');
    return;
  }
  preencherCategoriaESubcategoria(iaSugCatId, iaSugSubId);
  const chip = document.getElementById('ia-chip');
  if (chip) chip.classList.remove('show');
  iaSugCatId = null;
  iaSugSubId = null;
}


function getCategoriaNomeById(id) {
  if (!id) return 'Sem categoria';
  const found = CATS_RAW.find(c => Number(c.id) === Number(id));
  return found ? found.nome : 'Sem categoria';
}

function getCategoriaTipo(id) {
  if (!id) return '';
  const found = CATS_RAW.find(c => Number(c.id) === Number(id));
  return found ? String(found.tipo || '') : '';
}

function getSubNome(catId, subId) {
  if (!catId || !subId) return '';
  const found = (SUBS_MAP[catId] || []).find(s => Number(s.id) === Number(subId));
  return found ? found.nome : '';
}

function getMeioNome(meio) {
  const valor = String(meio || '').trim();
  if (!valor) return 'Não definido';
  if (valor === 'dinheiro') return 'Dinheiro';
  if (valor === 'pix') return 'Pix';
  if (valor.startsWith('conta_')) {
    const id = Number(valor.split('_')[1]);
    const conta = CONTAS.find(c => Number(c.id) === id);
    return conta ? `Conta: ${conta.nome}` : 'Conta';
  }
  if (valor.startsWith('pix_')) {
    const id = Number(valor.split('_')[1]);
    const conta = CONTAS.find(c => Number(c.id) === id);
    return conta ? `Pix — ${conta.nome}` : 'Pix';
  }
  if (valor.startsWith('cartao_')) {
    const id = Number(valor.split('_')[1]);
    const cartao = CARTOES.find(c => Number(c.id) === id);
    return cartao ? `Cartão: ${cartao.nome}` : 'Cartão';
  }
  return valor;
}

function fmtDataCurta(dataIso) {
  if (!dataIso) return 'Hoje';
  const [y,m,d] = String(dataIso).split('-');
  if (!y || !m || !d) return dataIso;
  return `${d}/${m}/${y}`;
}

function setAssistBusy(isBusy, label='Processar') {
  assistBusy = isBusy;
  const btn = document.getElementById('assist-btn-processar');
  if (btn) {
    btn.disabled = isBusy;
    btn.innerHTML = isBusy ? '<span class="spin"></span>' : `<i class="bi bi-stars"></i> ${label}`;
  }
  renderAssistStatus();
  initAssistOnboarding();
}


function setAssistMode(mode) {
  assistMode = mode === 'perguntar' ? 'perguntar' : 'lancar';
  const helper = document.getElementById('assist-helper-text');
  if (helper) {
    helper.textContent = assistMode === 'perguntar'
      ? 'Pergunte sobre o mês, orçamento, reserva ou categorias. A resposta aparece no histórico.'
      : 'Digite um lançamento em linguagem natural para gerar uma prévia estruturada.';
  }
  ['lancar','perguntar'].forEach(m => {
    document.getElementById(`assist-mode-${m}`)?.classList.toggle('active', m === assistMode);
  });
  renderAssistStatus();
  saveAssistState();
}

function ensureAssistHistoryVisible() {
  const el = document.getElementById('assist-history');
  if (!el) return;
  if (!assistHistory.length) {
    el.innerHTML = '<div class="assist-empty"><i class="bi bi-stars"></i>Nenhuma interação ainda.<br>Experimente “Mercado 156 no crédito hoje” ou toque em “Foto do recibo”.</div>';
  }
}

function appendAssistMessage(role, body, meta='') {
  if (role === 'user') markAssistOnboardingSeen();
  assistHistory.push({ role, body, meta });
  const wrap = document.getElementById('assist-history');
  refreshAssistGuidance();
  if (wrap) {
    wrap.innerHTML = assistHistory.map(msg => `
      <div class="assist-msg ${msg.role === 'user' ? 'user' : ''}">
        <div class="assist-msg-role">${msg.role === 'user' ? 'Você' : 'Assistente'}</div>
        <div class="assist-msg-body">${nl2br(msg.body)}</div>
        ${msg.meta ? `<div class="assist-note" style="margin-top:8px;">${escHtml(msg.meta)}</div>` : ''}
      </div>
    `).join('');
    wrap.scrollTop = wrap.scrollHeight;
  }
  saveAssistState();
  initAssistOnboarding();
}

function clearAssistPreview() {
  assistPreview = null;
  assistDraft = null;
  const el = document.getElementById('assist-preview');
  if (el) {
    el.classList.remove('show');
    el.innerHTML = '';
  }
  renderAssistStatus();
  saveAssistState();
}

function getAssistNatureza(preview) {
  const tipoCategoria = getCategoriaTipo(preview.id_categoria);
  if (tipoCategoria === 'Receita') return 'receita';
  if (tipoCategoria === 'Despesa') return 'gasto';
  if (preview.raw && typeof preview.raw.e_receita !== 'undefined') {
    return preview.raw.e_receita ? 'receita' : 'gasto';
  }
  const valorBase = Number(preview.valor_reais != null ? preview.valor_reais : ((preview.valor_centavos || 0) / 100) || 0);
  return valorBase > 0 && preview.kind === 'texto' ? 'gasto' : 'gasto';
}

function getAssistMeioChoices(natureza='gasto') {
  const contas = CONTAS.map(c => ({ value: `conta_${c.id}`, label: c.nome }));
  const pixPorConta = CONTAS.map(c => ({ value: `pix_${c.id}`, label: `Pix — ${c.nome}` }));
  const cartoes = CARTOES.map(c => ({ value: `cartao_${c.id}`, label: c.nome }));
  if (natureza === 'receita') {
    return [
      { value: 'dinheiro', label: 'Dinheiro' },
      ...contas,
      ...pixPorConta,
      ...(CONTAS.length ? [] : [{ value: 'pix', label: 'Pix' }]),
    ];
  }
  return [
    { value: 'dinheiro', label: 'Dinheiro' },
    ...contas,
    ...pixPorConta,
    ...(CONTAS.length ? [] : [{ value: 'pix', label: 'Pix' }]),
    ...cartoes,
  ];
}

function buildAssistDraft(preview) {
  const valorBase = Number(preview.valor_reais != null ? preview.valor_reais : ((preview.valor_centavos || 0) / 100) || 0);
  return normalizeAssistDraft({
    source: preview.source || 'texto',
    kind: preview.kind || 'texto',
    descricao: preview.descricao || '',
    valor: Math.abs(valorBase),
    data: preview.data || hj(),
    id_categoria: preview.id_categoria ? Number(preview.id_categoria) : null,
    id_subcategoria: preview.id_subcategoria ? Number(preview.id_subcategoria) : null,
    meio_pagamento: preview.meio_pagamento || 'dinheiro',
    parcelas: Math.max(1, Number(preview.parcelas || 1)),
    periodicidade_recorrencia: preview.periodicidade_recorrencia || '',
    debito_automatico: Boolean(preview.debito_automatico),
    natureza: getAssistNatureza(preview),
    confianca: preview.confianca,
    raw: preview.raw || {},
  });
}

function normalizeAssistDraft(input) {
  const draft = { ...input };
  draft.descricao = String(draft.descricao || '').trim();
  draft.valor = Math.max(0, Number(draft.valor || 0));
  draft.data = draft.data || hj();
  draft.id_categoria = draft.id_categoria ? Number(draft.id_categoria) : null;
  draft.id_subcategoria = draft.id_subcategoria ? Number(draft.id_subcategoria) : null;
  draft.parcelas = Math.max(1, Math.min(360, Number(draft.parcelas || 1)));
  draft.periodicidade_recorrencia = String(draft.periodicidade_recorrencia || '').trim().toLowerCase();
  draft.debito_automatico = Boolean(draft.debito_automatico);
  draft.natureza = draft.natureza === 'receita' ? 'receita' : 'gasto';

  const tipoCategoria = getCategoriaTipo(draft.id_categoria);
  if (tipoCategoria === 'Receita') draft.natureza = 'receita';
  if (tipoCategoria === 'Despesa') draft.natureza = 'gasto';

  const meios = getAssistMeioChoices(draft.natureza);
  if (!meios.some(opt => opt.value === draft.meio_pagamento)) {
    draft.meio_pagamento = meios.length ? meios[0].value : 'dinheiro';
  }

  if (draft.natureza === 'receita') {
    draft.parcelas = 1;
    draft.debito_automatico = false;
    if (String(draft.meio_pagamento).startsWith('cartao_')) {
      draft.meio_pagamento = meios.length ? meios[0].value : 'dinheiro';
    }
  }

  if (draft.periodicidade_recorrencia) draft.parcelas = 1;
  if (draft.parcelas > 1) draft.periodicidade_recorrencia = '';

  const subs = draft.id_categoria ? (SUBS_MAP[draft.id_categoria] || []) : [];
  if (!subs.some(s => Number(s.id) === Number(draft.id_subcategoria))) draft.id_subcategoria = null;

  return draft;
}

function getAssistSignedValue() {
  if (!assistDraft) return 0;
  const base = Math.abs(Number(assistDraft.valor || 0));
  return assistDraft.natureza === 'receita' ? base : -base;
}

function getAssistAutomationLabel() {
  if (!assistDraft) return 'Salvar uma vez';
  if (assistDraft.periodicidade_recorrencia) return `Recorrente (${assistDraft.periodicidade_recorrencia})`;
  if (Number(assistDraft.parcelas || 1) > 1) return `${Number(assistDraft.parcelas || 1)} parcelas`;
  return 'Salvar uma vez';
}

function buildAssistCategoryOptions() {
  const tipoAlvo = assistDraft && assistDraft.natureza === 'receita' ? 'Receita' : 'Despesa';
  return CATS_RAW
    .filter(cat => String(cat.tipo || '') === tipoAlvo)
    .map(cat => `<option value="${cat.id}" ${Number(assistDraft?.id_categoria) === Number(cat.id) ? 'selected' : ''}>${escHtml(cat.nome)}</option>`)
    .join('');
}

function buildAssistSubcategoryOptions() {
  const catId = assistDraft?.id_categoria;
  const subs = catId ? (SUBS_MAP[catId] || []) : [];
  return subs
    .map(sub => `<option value="${sub.id}" ${Number(assistDraft?.id_subcategoria) === Number(sub.id) ? 'selected' : ''}>${escHtml(sub.nome)}</option>`)
    .join('');
}

function buildAssistMeioOptions() {
  return getAssistMeioChoices(assistDraft?.natureza || 'gasto')
    .map(opt => `<option value="${escHtml(opt.value)}" ${String(assistDraft?.meio_pagamento) === String(opt.value) ? 'selected' : ''}>${escHtml(opt.label)}</option>`)
    .join('');
}

function updateAssistSummary() {
  if (!assistDraft) return;
  const title = document.getElementById('assist-preview-title-live');
  const value = document.getElementById('assist-preview-value-live');
  const cat = document.getElementById('assist-preview-cat-live');
  const meio = document.getElementById('assist-preview-meio-live');
  const data = document.getElementById('assist-preview-data-live');
  const auto = document.getElementById('assist-preview-auto-live');
  if (title) title.textContent = assistDraft.descricao || 'Lançamento';
  if (value) value.textContent = `${assistDraft.natureza === 'receita' ? '+' : '-'} ${brl(Math.abs(assistDraft.valor || 0))}`;
  if (cat) {
    const catNome = getCategoriaNomeById(assistDraft.id_categoria);
    const subNome = getSubNome(assistDraft.id_categoria, assistDraft.id_subcategoria);
    cat.textContent = [catNome !== 'Sem categoria' ? catNome : '', subNome].filter(Boolean).join(' › ') || 'Sem categoria';
  }
  if (meio) meio.textContent = getMeioNome(assistDraft.meio_pagamento);
  if (data) data.textContent = fmtDataCurta(assistDraft.data);
  if (auto) auto.textContent = getAssistAutomationLabel();
  renderAssistStatus();
  saveAssistState();
}

function getAssistValidation() {
  const blockers = [];
  const warnings = [];
  if (!assistDraft) {
    return { blockers, warnings, ready: false };
  }
  if (!assistDraft.descricao) blockers.push('Informe uma descrição antes de salvar.');
  if (!(Number(assistDraft.valor) > 0)) blockers.push('Informe um valor maior que zero.');
  if (!assistDraft.data) blockers.push('Escolha a data do lançamento.');
  if (assistDraft.natureza === 'receita' && String(assistDraft.meio_pagamento || '').startsWith('cartao_')) {
    blockers.push('Receitas não podem entrar em cartão. Escolha dinheiro, conta ou Pix.');
  }
  if (Number(assistDraft.parcelas || 1) > 1 && !String(assistDraft.meio_pagamento || '').startsWith('cartao_')) {
    blockers.push('Compra parcelada precisa estar vinculada a um cartão.');
  }
  if (assistDraft.periodicidade_recorrencia && Number(assistDraft.parcelas || 1) > 1) {
    blockers.push('Escolha recorrência ou parcelamento, não os dois ao mesmo tempo.');
  }
  if (!assistDraft.id_categoria) warnings.push('Categoria ainda não confirmada. Dá para salvar, mas a organização do mês fica pior.');
  if (assistPreview?.kind === 'ocr' && !assistDraft.id_categoria) warnings.push('Como veio de OCR, vale revisar com mais atenção a categoria e a descrição.');
  return { blockers, warnings, ready: blockers.length === 0 };
}

function renderAssistStatus() {
  const wrap = document.getElementById('assist-status');
  if (!wrap) return;
  const pills = [
    `<div class="assist-status-pill ${assistMode === 'perguntar' ? 'ready' : ''}"><i class="bi bi-${assistMode === 'perguntar' ? 'robot' : 'receipt-cutoff'}"></i>${assistMode === 'perguntar' ? 'Modo IA' : 'Modo lançamento'}</div>`
  ];
  if (assistPreview && assistDraft) {
    const validation = getAssistValidation();
    if (validation.blockers.length) {
      pills.push(`<div class="assist-status-pill error"><i class="bi bi-exclamation-octagon"></i>${validation.blockers.length} ajuste(s) obrigatório(s)</div>`);
    } else if (validation.warnings.length) {
      pills.push(`<div class="assist-status-pill warn"><i class="bi bi-exclamation-triangle"></i>Prévia revisável</div>`);
    } else {
      pills.push('<div class="assist-status-pill ready"><i class="bi bi-check2-circle"></i>Pronta para salvar</div>');
    }
  } else {
    pills.push('<div class="assist-status-pill"><i class="bi bi-lightning-charge"></i>Sem prévia ativa</div>');
  }
  if (assistBusy) pills.push('<div class="assist-status-pill"><span class="spin"></span>Processando</div>');
  wrap.innerHTML = pills.join('');

  const feedback = document.getElementById('assist-preview-feedback');
  const saveBtn = document.getElementById('assist-btn-save-preview');
  if (saveBtn) {
    const validation = assistDraft ? getAssistValidation() : { ready: false, blockers: [] };
    saveBtn.disabled = assistBusy || !validation.ready;
  }
  if (!feedback) return;
  if (!assistDraft) {
    feedback.innerHTML = '<div class="assist-feedback-item info"><i class="bi bi-info-circle"></i><div>Quando a prévia aparecer, revise categoria, origem financeira e data antes de salvar.</div></div>';
    return;
  }
  const validation = getAssistValidation();
  const items = [];
  validation.blockers.forEach(msg => items.push(`<div class="assist-feedback-item error"><i class="bi bi-exclamation-octagon"></i><div>${escHtml(msg)}</div></div>`));
  validation.warnings.forEach(msg => items.push(`<div class="assist-feedback-item warn"><i class="bi bi-exclamation-triangle"></i><div>${escHtml(msg)}</div></div>`));
  if (!items.length) items.push('<div class="assist-feedback-item info"><i class="bi bi-check2-circle"></i><div>Prévia consistente. Você pode salvar direto ou mandar para o formulário manual.</div></div>');
  feedback.innerHTML = items.join('');
}

function syncAssistDraftFromInputs() {
  if (!assistDraft) return;
  const getVal = id => document.getElementById(id)?.value;
  const getChecked = id => Boolean(document.getElementById(id)?.checked);
  assistDraft = normalizeAssistDraft({
    ...assistDraft,
    descricao: getVal('assist-edit-desc'),
    valor: parseMoneyInput(getVal('assist-edit-valor')),
    data: getVal('assist-edit-data'),
    id_categoria: getVal('assist-edit-cat') || null,
    id_subcategoria: getVal('assist-edit-sub') || null,
    meio_pagamento: getVal('assist-edit-meio') || 'dinheiro',
    parcelas: getVal('assist-edit-parcelas') || 1,
    periodicidade_recorrencia: getVal('assist-edit-recorrencia') || '',
    debito_automatico: getChecked('assist-edit-debito'),
    natureza: getVal('assist-edit-natureza') || assistDraft.natureza,
  });
  updateAssistSummary();
}

function onAssistDraftField(field, value) {
  if (!assistDraft) return;
  assistDraft = normalizeAssistDraft({ ...assistDraft, [field]: value });
  if (field === 'natureza' || field === 'id_categoria' || field === 'periodicidade_recorrencia' || field === 'parcelas' || field === 'meio_pagamento') {
    renderAssistPreview(assistPreview, { preserveDraft: true });
    return;
  }
  updateAssistSummary();
}

function renderAssistPreview(preview, options={}) {
  markAssistOnboardingSeen();
  assistPreview = preview;
  refreshAssistGuidance();
  assistDraft = options.preserveDraft && assistDraft ? normalizeAssistDraft({ ...assistDraft, raw: preview.raw || assistDraft.raw || {} }) : buildAssistDraft(preview);
  const el = document.getElementById('assist-preview');
  if (!el || !preview) return;
  const confianca = preview.confianca != null ? `${Number(preview.confianca).toFixed(0)}% de confiança` : '';
  const detalhe = preview.kind === 'ocr' ? 'Foto do recibo processada dentro do PWA.' : 'Prévia gerada por linguagem natural.';
  const hasSubs = Boolean(assistDraft.id_categoria && (SUBS_MAP[assistDraft.id_categoria] || []).length);
  const allowsParcelas = assistDraft.natureza !== 'receita' && String(assistDraft.meio_pagamento || '').startsWith('cartao_');
  el.innerHTML = `
    <div class="assist-preview-top">
      <div>
        <div class="assist-preview-kind">${preview.kind === 'ocr' ? 'Foto do recibo' : 'Prévia do lançamento'}</div>
        <div class="assist-preview-title" id="assist-preview-title-live">${escHtml(assistDraft.descricao || 'Lançamento')}</div>
        <div class="assist-preview-meta">${escHtml(detalhe)} ${confianca ? '• ' + escHtml(confianca) : ''}</div>
      </div>
      <div class="assist-preview-value" id="assist-preview-value-live">${assistDraft.natureza === 'receita' ? '+' : '-'} ${escHtml(brl(Math.abs(assistDraft.valor || 0)))}</div>
    </div>
    <div class="assist-preview-grid">
      <div class="assist-mini">
        <div class="assist-mini-lbl">Categoria</div>
        <div class="assist-mini-val" id="assist-preview-cat-live">${escHtml(([getCategoriaNomeById(assistDraft.id_categoria) !== 'Sem categoria' ? getCategoriaNomeById(assistDraft.id_categoria) : '', getSubNome(assistDraft.id_categoria, assistDraft.id_subcategoria)].filter(Boolean).join(' › ') || 'Sem categoria'))}</div>
      </div>
      <div class="assist-mini">
        <div class="assist-mini-lbl">Origem</div>
        <div class="assist-mini-val" id="assist-preview-meio-live">${escHtml(getMeioNome(assistDraft.meio_pagamento))}</div>
      </div>
      <div class="assist-mini">
        <div class="assist-mini-lbl">Data</div>
        <div class="assist-mini-val" id="assist-preview-data-live">${escHtml(fmtDataCurta(assistDraft.data))}</div>
      </div>
      <div class="assist-mini">
        <div class="assist-mini-lbl">Automação</div>
        <div class="assist-mini-val" id="assist-preview-auto-live">${escHtml(getAssistAutomationLabel())}</div>
      </div>
    </div>
    <div class="assist-editor-grid">
      <div class="assist-editor-field assist-editor-span-2">
        <label class="assist-editor-label" for="assist-edit-desc">Descrição</label>
        <input id="assist-edit-desc" class="assist-editor-input" type="text" value="${escHtml(assistDraft.descricao)}" oninput="onAssistDraftField('descricao', this.value)">
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-valor">Valor</label>
        <input id="assist-edit-valor" class="assist-editor-input" type="text" value="${escHtml(brlS(Math.abs(assistDraft.valor || 0)))}" oninput="onAssistDraftField('valor', parseMoneyInput(this.value))">
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-data">Data</label>
        <input id="assist-edit-data" class="assist-editor-input" type="date" value="${escHtml(assistDraft.data || hj())}" onchange="onAssistDraftField('data', this.value)">
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-natureza">Natureza</label>
        <select id="assist-edit-natureza" class="assist-editor-input" onchange="onAssistDraftField('natureza', this.value)">
          <option value="gasto" ${assistDraft.natureza === 'gasto' ? 'selected' : ''}>Despesa</option>
          <option value="receita" ${assistDraft.natureza === 'receita' ? 'selected' : ''}>Receita</option>
        </select>
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-cat">Categoria</label>
        <select id="assist-edit-cat" class="assist-editor-input" onchange="onAssistDraftField('id_categoria', this.value)">
          <option value="">Sem categoria</option>
          ${buildAssistCategoryOptions()}
        </select>
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-sub">Subcategoria</label>
        <select id="assist-edit-sub" class="assist-editor-input" ${hasSubs ? '' : 'disabled'} onchange="onAssistDraftField('id_subcategoria', this.value)">
          <option value="">Nenhuma</option>
          ${buildAssistSubcategoryOptions()}
        </select>
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-meio">Origem financeira</label>
        <select id="assist-edit-meio" class="assist-editor-input" onchange="onAssistDraftField('meio_pagamento', this.value)">
          ${buildAssistMeioOptions()}
        </select>
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-parcelas">Parcelas</label>
        <input id="assist-edit-parcelas" class="assist-editor-input" type="number" min="1" max="360" value="${Math.max(1, Number(assistDraft.parcelas || 1))}" ${allowsParcelas ? '' : 'disabled'} onchange="onAssistDraftField('parcelas', this.value)">
      </div>
      <div class="assist-editor-field">
        <label class="assist-editor-label" for="assist-edit-recorrencia">Recorrência</label>
        <select id="assist-edit-recorrencia" class="assist-editor-input" onchange="onAssistDraftField('periodicidade_recorrencia', this.value)">
          <option value="" ${!assistDraft.periodicidade_recorrencia ? 'selected' : ''}>Não repetir</option>
          <option value="mensal" ${assistDraft.periodicidade_recorrencia === 'mensal' ? 'selected' : ''}>Mensal</option>
          <option value="semanal" ${assistDraft.periodicidade_recorrencia === 'semanal' ? 'selected' : ''}>Semanal</option>
          <option value="anual" ${assistDraft.periodicidade_recorrencia === 'anual' ? 'selected' : ''}>Anual</option>
        </select>
      </div>
      <label class="assist-toggle assist-editor-span-2">
        <input id="assist-edit-debito" type="checkbox" ${assistDraft.debito_automatico ? 'checked' : ''} ${assistDraft.natureza === 'receita' ? 'disabled' : ''} onchange="onAssistDraftField('debito_automatico', this.checked)">
        <span>Marcar como débito automático quando fizer sentido</span>
      </label>
    </div>
    <div id="assist-preview-feedback" class="assist-feedback"></div>
    <div class="assist-actions">
      <button type="button" class="fp-pwa-primary" id="assist-btn-save-preview" onclick="confirmarAssistPreview()"><i class="bi bi-check-lg"></i>Confirmar e salvar</button>
      <button type="button" class="fp-pwa-secondary" onclick="enviarPreviewParaFormulario()"><i class="bi bi-lightning-charge"></i>Editar no lançar</button>
      <button type="button" class="fp-pwa-secondary" onclick="renderAssistPreview(assistPreview)"><i class="bi bi-arrow-counterclockwise"></i>Voltar à sugestão</button>
      <button type="button" class="fp-pwa-secondary" onclick="clearAssistPreview()"><i class="bi bi-x-lg"></i>Descartar</button>
    </div>
  `;
  bindMoneyMask('assist-edit-valor');
  el.classList.add('show');
  renderAssistStatus();
  saveAssistState();
}

function buildTextPreview(data) {
  const valorReais = Number(data.valor_reais || 0);
  return {
    source: 'texto',
    kind: 'texto',
    descricao: data.descricao || 'Lançamento por texto',
    valor_reais: valorReais,
    valorFormatado: brl(Math.abs(valorReais)),
    data: data.data || hj(),
    id_categoria: data.id_categoria || null,
    id_subcategoria: data.id_subcategoria || null,
    catNome: data.cat_nome || '',
    subNome: data.sub_nome || '',
    meio_pagamento: data.meio_pagamento || 'dinheiro',
    meioNome: data.meio_nome || getMeioNome(data.meio_pagamento),
    parcelas: Math.max(1, Number(data.parcelas || 1)),
    periodicidade_recorrencia: data.periodicidade_recorrencia || '',
    debito_automatico: Boolean(data.debito_automatico),
    confianca: Number(data.confianca || 0),
    raw: data,
  };
}

function buildOcrPreview(data) {
  const valorCentavos = Number(data.valor || 0);
  return {
    source: 'ocr',
    kind: 'ocr',
    descricao: data.descricao || 'Compra via OCR',
    valor_centavos: valorCentavos,
    valorFormatado: brl(Math.abs(valorCentavos) / 100),
    data: data.data || hj(),
    id_categoria: data.id_categoria || null,
    id_subcategoria: data.id_subcategoria || null,
    catNome: data.nome_categoria || '',
    subNome: data.nome_subcategoria || '',
    meio_pagamento: data.meio_pagamento_sugerido || data.meio_pagamento || 'dinheiro',
    meioNome: data.meio_nome_sugerido || getMeioNome(data.meio_pagamento_sugerido || data.meio_pagamento),
    parcelas: 1,
    periodicidade_recorrencia: data.periodicidade_recorrencia || '',
    debito_automatico: Boolean(data.debito_automatico),
    confianca: Number((data.confianca || 0) * 100),
    ai_feedback: data.ai_feedback || null,
    raw: data,
  };
}

async function analisarAssistente() {
  if (assistBusy) return;
  const input = document.getElementById('assist-input');
  const texto = (input?.value || '').trim();
  if (!texto) {
    showToast('Digite uma mensagem para o assistente.', 'danger');
    return;
  }
  appendAssistMessage('user', texto, assistMode === 'perguntar' ? 'Pergunta para a IA' : 'Prévia por texto');
  clearAssistPreview();
  setAssistBusy(true);
  try {
    if (assistMode === 'perguntar') {
      const d = await fpFetchJSON('/api/assistente', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
        credentials: 'same-origin',
        body: JSON.stringify({ mensagem: texto, historico: assistHistory.slice(-6) }),
      });
      if (!d || d._fpError || d.erro) throw new Error((d && (d.error || d.erro)) || 'Falha ao consultar a IA.');
      appendAssistMessage('assistant', d.resposta || 'A IA não retornou conteúdo.', d.acao_executada ? 'A IA também executou uma ação no sistema.' : 'Resposta analítica');
    } else {
      const d = await fpFetchJSON('/api/lancar-texto/analisar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
        credentials: 'same-origin',
        body: JSON.stringify({ texto }),
      });
      if (!d || d._fpError || d.erro) throw new Error((d && (d.erro || d.error)) || 'Falha ao interpretar o lançamento.');
      const preview = buildTextPreview(d);
      renderAssistPreview(preview);
      appendAssistMessage('assistant', `Prévia pronta para ${preview.descricao} em ${preview.valorFormatado}.`, 'Revise a categoria, a origem e confirme para salvar.');
    }
  } catch (err) {
    const msg = handleRequestError(err, 'Erro ao processar o assistente.');
    appendAssistMessage('assistant', msg, 'Erro');
    showToast(msg, 'danger');
  } finally {
    setAssistBusy(false);
  }
}

function usarSugestaoAssistente(texto, mode='lancar') {
  const input = document.getElementById('assist-input');
  if (input) input.value = texto;
  setAssistMode(mode);
  input?.focus();
  saveAssistState();
}

function limparAssistente() {
  const input = document.getElementById('assist-input');
  if (input) input.value = '';
  assistHistory = [];
  ensureAssistHistoryVisible();
  clearAssistPreview();
  setAssistMode('lancar');
  clearPersistedAssistState();
  renderAssistStatus();
  initAssistOnboarding();
}

function abrirAssistentePeloFormulario() {
  mudarAba('assistente');
  setAssistMode('lancar');
  const desc = document.getElementById('quick-desc')?.value?.trim() || '';
  const valor = document.getElementById('quick-valor')?.value?.trim() || '';
  const input = document.getElementById('assist-input');
  if (input && !input.value.trim()) {
    input.value = [desc, valor ? `R$ ${valor}` : ''].filter(Boolean).join(' ');
  }
}

function abrirAssistenteComFoto() {
  mudarAba('assistente');
  setAssistMode('lancar');
  const helper = document.getElementById('assist-helper-text');
  if (helper) helper.textContent = 'Envie a foto do recibo. O OCR monta a prévia e você revisa antes de salvar.';
  saveAssistState();
  document.getElementById('assist-file')?.click();
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function processarFotoAssistente(file) {
  if (!file || assistBusy) return;
  clearAssistPreview();
  appendAssistMessage('user', `Foto enviada: ${file.name || 'recibo'}`, 'OCR dentro do PWA');
  setAssistBusy(true);
  try {
    const imagem = await fileToDataUrl(file);
    const d = await fpFetchJSON('/api/ocr/processar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      credentials: 'same-origin',
      body: JSON.stringify({ imagem }),
    });
    if (!d || d._fpError || d.erro) throw new Error((d && (d.erro || d.error)) || 'Não foi possível ler o recibo.');
    const preview = buildOcrPreview(d);
    renderAssistPreview(preview);
    appendAssistMessage('assistant', `Recibo lido com sucesso. Prévia pronta para ${preview.descricao}.`, 'Revise e confirme para salvar.');
  } catch (err) {
    const msg = handleRequestError(err, 'Erro ao processar foto.');
    appendAssistMessage('assistant', msg, 'Erro');
    showToast(msg, 'danger');
  } finally {
    const input = document.getElementById('assist-file');
    if (input) input.value = '';
    setAssistBusy(false);
  }
}

async function confirmarAssistPreview() {
  if (!assistPreview || assistBusy) return;
  syncAssistDraftFromInputs();
  const validation = getAssistValidation();
  if (validation.blockers.length) {
    showToast(validation.blockers[0], 'danger');
    renderAssistStatus();
    return;
  }
  setAssistBusy(true);
  try {
    const raw = assistPreview.raw || {};
    const payload = {
      descricao: assistDraft.descricao,
      valor: getAssistSignedValue(),
      data: assistDraft.data || hj(),
      id_categoria: assistDraft.id_categoria || null,
      id_subcategoria: assistDraft.id_subcategoria || null,
      meio_pagamento: assistDraft.meio_pagamento || 'dinheiro',
      parcelas: Math.max(1, Number(assistDraft.parcelas || 1)),
      periodicidade_recorrencia: assistDraft.periodicidade_recorrencia || '',
      debito_automatico: Boolean(assistDraft.debito_automatico),
      ai_feedback: raw.ai_feedback || null,
    };
    const d = await fpFetchJSON('/api/lancar-texto/salvar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      credentials: 'same-origin',
      body: JSON.stringify(payload),
    });
    if (!d || d._fpError || d.erro) throw new Error((d && (d.erro || d.error)) || 'Falha ao salvar lançamento pelo assistente.');
    if (d.queued) {
      appendAssistMessage('assistant', d.message || 'Lançamento guardado na fila offline.', 'Será sincronizado quando a conexão voltar.');
      showToast(d.message || 'Lançamento guardado na fila offline.', 'success');
      const input = document.getElementById('assist-input');
      if (input) input.value = '';
      clearAssistPreview();
      updatePendingQueueState((pendingQueueCount || 0) + 1, { silent: true });
      saveAssistState();
    } else {
      appendAssistMessage('assistant', d.mensagem || 'Lançamento salvo com sucesso.', assistPreview.source === 'ocr' ? 'OCR revisado e confirmado' : 'Prévia revisada e confirmada');
      showToast('Lançamento salvo pelo assistente ✓', 'success');
      const input = document.getElementById('assist-input');
      if (input) input.value = '';
      clearAssistPreview();
      saveAssistState();
      snapshot = null;
      await carregarSnapshot('hoje');
      mudarAba('hoje');
    }
  } catch (err) {
    const msg = handleRequestError(err, 'Erro ao salvar pelo assistente.');
    appendAssistMessage('assistant', msg, 'Erro');
    showToast(msg, 'danger');
  } finally {
    setAssistBusy(false);
  }
}

function enviarPreviewParaFormulario() {
  if (!assistPreview) return;
  syncAssistDraftFromInputs();
  const valorBase = Math.abs(Number(assistDraft?.valor || 0));
  const isReceita = assistDraft?.natureza === 'receita';
  const isParcelado = Number(assistDraft?.parcelas || 1) > 1 && String(assistDraft?.meio_pagamento || '').startsWith('cartao_');
  const isAssinatura = Boolean(assistDraft?.periodicidade_recorrencia);
  setTipo(isReceita ? 'receita' : (isParcelado ? 'parcelado' : (isAssinatura ? 'assinatura' : 'gasto')));
  document.getElementById('quick-valor').value = brlS(Math.abs(valorBase));
  document.getElementById('quick-desc').value = assistDraft?.descricao || '';
  document.getElementById('quick-data').value = assistDraft?.data || hj();
  catSel = assistDraft?.id_categoria || null;
  renderCatChips();
  document.getElementById('quick-cat-select').value = assistDraft?.id_categoria ? String(assistDraft.id_categoria) : '';
  if (assistDraft?.id_categoria) carregarSubs(assistDraft.id_categoria);
  document.getElementById('quick-sub').value = assistDraft?.id_subcategoria ? String(assistDraft.id_subcategoria) : '';
  if (isParcelado) document.getElementById('quick-parcelas').value = String(Math.max(2, Number(assistDraft?.parcelas || 2)));
  if (isAssinatura) document.getElementById('quick-dia-venc').value = String((assistDraft?.data || hj()).split('-')[2] || '1');
  meioSel = assistDraft?.meio_pagamento || meioSel;
  renderMeios();
  mudarAba('lancar');
  saveAssistState();
  showToast('Prévia enviada para o formulário.', 'success');
}

function registrarShellPwa() {
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.register('/sw.js?v=' + encodeURIComponent(typeof APP_VERSION !== 'undefined' && APP_VERSION ? APP_VERSION : 'pwa'), { scope: '/', updateViaCache: 'none' })
    .then(reg => {
      const avisarAtualizacao = () => {
        if (!reg.waiting) return;
        showRuntimeBanner('info', 'Existe uma versão nova do PWA pronta para aplicar.', {
          sticky: true,
          primary: {
            label: 'Atualizar agora',
            onClick: () => {
              try { reg.waiting.postMessage({ type: 'SKIP_WAITING' }); } catch (_) { window.location.reload(); }
            }
          },
          secondary: {
            label: 'Depois',
            onClick: () => hideRuntimeBanner(true)
          }
        });
      };
      avisarAtualizacao();
      if (document.visibilityState === 'visible') reg.update().catch(() => {});
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') reg.update().catch(() => {});
      });
      reg.addEventListener('updatefound', () => {
        const worker = reg.installing;
        if (!worker) return;
        worker.addEventListener('statechange', () => {
          if (worker.state === 'installed' && navigator.serviceWorker.controller) avisarAtualizacao();
        });
      });
      navigator.serviceWorker.addEventListener('message', (event) => {
        const data = event.data || {};
        if (data.type === 'QUEUE_STATUS' && typeof data.pendingCount === 'number') {
          updatePendingQueueState(data.pendingCount, { silent: true, items: Array.isArray(data.items) ? data.items : undefined });
        }
      });
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (swRefreshTriggered) return;
        swRefreshTriggered = true;
        window.location.reload();
      });
      window.addEventListener('online', () => {
        hideRuntimeBanner(true);
        try {
          if (reg.sync && reg.sync.register) reg.sync.register('financas-sync-pending').catch(() => {});
          if (reg.active) reg.active.postMessage({ type: 'SYNC_OFFLINE_QUEUE' });
        } catch (_) {}
        refreshOfflineQueueStatus({ silent: true });
      });
      window.addEventListener('offline', () => updateConnectionBanner());
      window.addEventListener('focus', () => refreshOfflineQueueStatus({ silent: true }));
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') refreshOfflineQueueStatus({ silent: true });
      });
      refreshOfflineQueueStatus({ silent: true });
    })
    .catch(() => {});
}

// ── Init ──────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', ()=>{
  document.getElementById('quick-data').value = hj();
  document.getElementById('trf-data').value   = hj();
  bindMoneyMask('quick-valor');
  bindMoneyMask('trf-valor');
  setTipo('gasto');
  restoreAssistState();
  setAssistMode(assistMode || 'lancar');
  ensureAssistHistoryVisible();
  if (assistPreview) renderAssistPreview(assistPreview, { preserveDraft: true });
  renderAssistStatus();
  refreshAssistGuidance();
  registrarShellPwa();
  initAssistOnboarding();
  updateConnectionBanner();
  renderOfflineQueueBar();
  renderPendingQueueSection();
  carregarSnapshot('header');

  document.getElementById('quick-desc').addEventListener('input', function(){
    clearTimeout(iaTimer);
    iaTimer = setTimeout(()=>sugerirIA(this.value.trim()), 600);
  });

  document.getElementById('assist-input')?.addEventListener('input', () => {
    refreshAssistGuidance();
    saveAssistState();
    renderAssistStatus();
  });
  document.getElementById('assist-input')?.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      analisarAssistente();
    }
  });

  document.getElementById('assist-file')?.addEventListener('change', (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) processarFotoAssistente(file);
  });

  const params = new URLSearchParams(window.location.search);
  const abaInicial = params.get('aba') || restoredAssistTab;
  const modoInicial = params.get('modo');
  const acaoInicial = params.get('acao');
  if (abaInicial && ['assistente','hoje','mes','lancar'].includes(abaInicial)) {
    mudarAba(abaInicial);
  }
  if (modoInicial && ['lancar','perguntar'].includes(modoInicial)) {
    setAssistMode(modoInicial);
  }
  if (SHARED_TEXT) {
    const input = document.getElementById('assist-input');
    if (input) input.value = SHARED_TEXT;
    mudarAba('assistente');
    setAssistMode(modoInicial && ['lancar','perguntar'].includes(modoInicial) ? modoInicial : 'lancar');
    analisarAssistente();
  } else if (acaoInicial === 'foto') {
    mudarAba('assistente');
    setAssistMode('lancar');
    showToast('Toque em “Foto do recibo” para abrir a câmera dentro do assistente.', 'success');
  }
  renderAssistStatus();
  saveAssistState();
});

// ── Salvar ────────────────────────────────────────────────────────────────────
async function salvar() {
  const btn   = document.getElementById('btn-salvar');
  const valor = parseMoneyInput(document.getElementById('quick-valor').value||0);
  const desc  = document.getElementById('quick-desc').value.trim();
  if(!valor||valor<=0) { showToast('Informe o valor.','danger'); return; }
  if(!desc)             { showToast('Informe a descrição.','danger'); return; }

  const sinal   = tipoAtual==='receita' ? 1 : -1;
  const parcelas= tipoAtual==='parcelado' ? Math.max(2,Math.min(parseInt(document.getElementById('quick-parcelas').value)||2,360)) : 1;
  const diaVenc = tipoAtual==='assinatura' ? Math.max(1,Math.min(parseInt(document.getElementById('quick-dia-venc').value)||1,31)) : null;

  if (!meioSel) { showToast('Selecione a origem financeira.','danger'); return; }
  if (tipoAtual === 'receita' && String(meioSel).startsWith('cartao_')) { showToast('Receita deve entrar em dinheiro, conta ou pix.','danger'); return; }
  if (tipoAtual === 'parcelado' && !String(meioSel).startsWith('cartao_')) { showToast('Compra parcelada precisa de um cartão.','danger'); return; }

  btn.disabled=true; btn.innerHTML='<span class="spin"></span>';
  try {
    const d = await fpFetchJSON('/api/quick/lancar',{
      method:'POST',
      headers:{'Content-Type':'application/json','X-CSRFToken':CSRF},
      credentials:'same-origin',
      body: JSON.stringify({
        valor: sinal*valor, descricao: desc,
        id_categoria: catSel||null,
        id_subcategoria: document.getElementById('quick-sub').value ? parseInt(document.getElementById('quick-sub').value) : null,
        meio_pagamento: meioSel,
        data: document.getElementById('quick-data').value||hj(),
        notas: document.getElementById('quick-notas').value.trim()||null,
        tipo: tipoAtual, parcelas, dia_vencimento: diaVenc,
        periodicidade: tipoAtual==='assinatura' ? 'mensal' : '',
      }),
    });
    if(d && d.ok) {
      if (d.queued) {
        showToast(d.message || 'Lançamento guardado na fila offline.','success');
        resetForm();
        updatePendingQueueState((pendingQueueCount || 0) + 1, { silent: true });
        renderOfflineQueueBar();
      } else {
        const msg = d.parcelas>1 ? `${d.parcelas}x de ${brl(d.valor/d.parcelas)} ✓` : `Salvo: ${brl(d.valor)} ✓`;
        showToast(msg,'success');
        resetForm();
        snapshot = null;
        mudarAba('hoje');
      }
    } else { showToast(d.mensagem||'Erro ao salvar.','danger'); }
  } catch(e) { showToast(handleRequestError(e, 'Erro ao salvar.'),'danger'); }
  finally { btn.disabled=false; btn.innerHTML='<i class="bi bi-check-lg"></i> Salvar'; }
}

// ── Transferência ─────────────────────────────────────────────────────────────
async function salvarTransferencia() {
  const btn    = document.getElementById('btn-transferir');
  const valor  = document.getElementById('trf-valor').value.trim();
  const origem = document.getElementById('trf-origem').value;
  const dest   = document.getElementById('trf-destino').value;
  const desc   = document.getElementById('trf-desc').value.trim()||'Transferência';
  const data   = document.getElementById('trf-data').value||hj();
  if(!valor||parseMoneyInput(valor)<=0) { showToast('Informe o valor.','danger'); return; }
  if(!origem)  { showToast('Selecione a conta de origem.','danger'); return; }
  if(!dest)    { showToast('Selecione a conta de destino.','danger'); return; }
  if(origem===dest) { showToast('Origem e destino iguais.','danger'); return; }
  btn.disabled=true; btn.innerHTML='<span class="spin"></span>';
  try {
    const body = new URLSearchParams({csrf_token:CSRF,conta_origem:origem,conta_destino:dest,valor: String(parseMoneyInput(valor)).replace('.',','),descricao:desc,data});
    const r = await fpFetch('/transferencias',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-CSRFToken':CSRF},credentials:'same-origin',redirect:'follow',body:body.toString()});
    const payload = await readResponsePayload(r, 'Erro ao transferir.');
    if(payload.kind === 'json' && payload.data && payload.data.queued) {
      showToast(payload.data.message || 'Transferência guardada na fila offline.','success');
      document.getElementById('trf-valor').value='';
      document.getElementById('trf-desc').value='';
      document.getElementById('trf-origem').value='';
      document.getElementById('trf-destino').value='';
      updatePendingQueueState((pendingQueueCount || 0) + 1, { silent: true });
    } else if(r.ok||r.redirected) {
      showToast('Transferência realizada ✓','success');
      document.getElementById('trf-valor').value='';
      document.getElementById('trf-desc').value='';
      document.getElementById('trf-origem').value='';
      document.getElementById('trf-destino').value='';
      snapshot=null;
      setTipo('gasto');
      mudarAba('hoje');
    } else { showToast('Erro ao transferir.','danger'); }
  } catch(e) { showToast(handleRequestError(e, 'Erro ao transferir.'),'danger'); }
  finally { btn.disabled=false; btn.innerHTML='<i class="bi bi-arrow-left-right"></i> Transferir'; }
}

// ── Reset ─────────────────────────────────────────────────────────────────────
function resetForm() {
  document.getElementById('quick-valor').value='';
  document.getElementById('quick-desc').value='';
  document.getElementById('quick-notas').value='';
  document.getElementById('ia-chip').classList.remove('show');
  iaSugCatId = null;
  iaSugSubId = null;
  catSel=null;
  document.getElementById('quick-data').value=hj();
  document.getElementById('quick-sub').innerHTML='<option value="">Nenhuma</option>';
  restaurarMeio();
  // Fecha mais opções
  maisAberto=false;
  document.getElementById('mais-body').style.display='none';
  document.getElementById('mais-icon').className='bi bi-chevron-down';
  // Volta para tipo Gasto
  setTipo('gasto');
  document.getElementById('sheet-scroll').scrollTop=0;
}

// ── Abas ──────────────────────────────────────────────────────────────────────
function mudarAba(aba) {
  ['lancar','assistente','hoje','mes'].forEach(a=>{
    document.getElementById('aba-'+a)?.classList.toggle('active', a===aba);
    document.getElementById('tab-'+a)?.classList.toggle('active', a===aba);
  });
  if((aba==='hoje'||aba==='mes')&&!snapshot) carregarSnapshot(aba);
  else if(snapshot) renderSnapshot(aba);
  if (aba === 'assistente') {
    ensureAssistHistoryVisible();
    initAssistOnboarding();
    document.getElementById('assist-input')?.focus();
  }
  saveAssistState();
}


// ── Snapshot ──────────────────────────────────────────────────────────────────
async function carregarSnapshot(aba) {
  try {
    const d = await fpFetchJSON('/api/quick/snapshot',{credentials:'same-origin'});
    if (!d || d._fpError) throw new Error((d && d.erro) || 'Não foi possível atualizar o resumo do PWA.');
    if(d && d.offline) {
      showToast('Offline — dados do último acesso.','warning');
      updateConnectionBanner();
    }
    snapshot = d;
    renderSnapshot(aba||'all');
  } catch(e) {
    const msg = handleRequestError(e, 'Não foi possível atualizar o resumo do PWA.');
    if (msg.includes('sessão')) showToast(msg, 'warning');
  }
}

function renderSnapshot(aba) {
  if(!snapshot||!snapshot.ok) return;
  const d = snapshot;

  // Fundo escuro — sempre atualiza
  const sv = document.getElementById('bg-saldo');
  sv.textContent = brl(d.saldo_mes);
  sv.className = 'bg-bal-value' + (d.saldo_mes<0?' negativo':'');
  const m = d.mes||'';
  const [y,mo] = m.split('-');
  const meses = ['','Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'];
  document.getElementById('bg-month').textContent = m ? meses[parseInt(mo)]+'/' + y : '';
  document.getElementById('bg-entradas').textContent = brlR(d.entradas_mes);
  document.getElementById('bg-saidas').textContent   = brlR(d.saidas_mes);
  const dHoje = d.saldo_dia||0;
  const hdEl = document.getElementById('bg-hoje');
  hdEl.textContent = brlR(Math.abs(dHoje));
  hdEl.className = 'bg-kpi-value' + (dHoje<0?' neg':dHoje>0?' pos':'');

  if(aba==='header') return;

  if(aba==='hoje'||aba==='all') {
    let ent=0, sai=0;
    (d.lancamentos_hoje||[]).forEach(l=>{ if(l.valor>0) ent+=l.valor; else sai+=Math.abs(l.valor); });
    document.getElementById('hoje-ent').textContent = brl(ent);
    document.getElementById('hoje-sai').textContent = brl(sai);
    renderListaHoje(d.lancamentos_hoje||[]);
  }

  if(aba==='mes'||aba==='all') {
    document.getElementById('mes-ent').textContent = brl(d.entradas_mes);
    document.getElementById('mes-sai').textContent = brl(d.saidas_mes);
    const sEl = document.getElementById('mes-saldo');
    sEl.textContent = brl(d.saldo_mes);
    sEl.className = 'kpi-mini-val' + (d.saldo_mes>=0?' pos':' neg');
    const orcEl = document.getElementById('orc-section');
    if(d.orc_pct>0) {
      orcEl.style.display='block';
      document.getElementById('orc-pct-lbl').textContent=d.orc_pct.toFixed(1)+'%';
      const fill=document.getElementById('orc-fill');
      fill.style.width=Math.min(d.orc_pct,100)+'%';
      fill.style.background=d.orc_pct>=90?'var(--despesa)':d.orc_pct>=70?'#F59E0B':'var(--brand)';
    } else {
      orcEl.style.display='none';
    }
    const cats=d.top_cats||[];
    if(cats.length) {
      document.getElementById('top-cats-wrap').style.display='block';
      document.getElementById('top-cats-lista').innerHTML=cats.map(c=>`
        <div class="cat-line">
          <div class="cat-dot"></div>
          <div class="cat-name">${c.nome}</div>
          <div class="cat-bar-wrap"><div class="cat-bar-fill" style="width:${Math.min(c.pct||0,100)}%;"></div></div>
          <div class="cat-val">${brl(c.valor)}</div>
        </div>`).join('');
    }
    const lm=d.lancamentos_mes||[];
    const wmEl=document.getElementById('ultimos-mes-wrap');
    const lmEl=document.getElementById('ultimos-mes-lista');
    if(wmEl&&lmEl&&lm.length) {
      wmEl.style.display='block';
      lmEl.innerHTML=lm.map(l=>{
        const eh=l.valor>0;
        return `<div class="swipe-item" style="cursor:default;">
          <div class="lanc-ico ${eh?'entrada':'saida'}"><i class="bi bi-${eh?'arrow-up':'arrow-down'}"></i></div>
          <div class="lanc-info"><div class="lanc-nome">${l.descricao}</div><div class="lanc-cat">${l.cat_nome||'Sem categoria'}</div></div>
          <div class="lanc-val ${eh?'entrada':'saida'}">${eh?'+':'−'}${brl(Math.abs(l.valor))}</div>
        </div>`;
      }).join('');
    }
  }
}

// ── Lista Hoje ────────────────────────────────────────────────────────────────
function renderListaHoje(lancamentos) {
  const lista = document.getElementById('hoje-lista');
  if(!lancamentos.length) {
    const extra = pendingQueueItems.length ? '<p>Há ações pendentes de sincronização logo acima.</p>' : '<p>Toque em ⚡ Lançar para registrar.</p>';
    lista.innerHTML=`<div class="empty-st"><i class="bi bi-check-circle"></i>Nenhum lançamento sincronizado hoje${extra}</div>`;
    return;
  }
  lista.innerHTML=lancamentos.map(l=>{
    const eh=l.valor>0;
    return `
      <div class="swipe-container" id="sc-${l.id}">
        <div class="swipe-item" id="si-${l.id}" data-id="${l.id}"
             data-desc="${(l.descricao||'').replace(/"/g,'&quot;')}" data-valor="${Math.abs(l.valor)}"
             ontouchstart="swipeStart(event,${l.id})" ontouchmove="swipeMove(event,${l.id})" ontouchend="swipeEnd(event,${l.id})">
          <div class="lanc-ico ${eh?'entrada':'saida'}"><i class="bi bi-${eh?'arrow-up':'arrow-down'}"></i></div>
          <div class="lanc-info"><div class="lanc-nome">${l.descricao}</div><div class="lanc-cat">${l.cat_nome||'Sem categoria'}</div></div>
          <div class="lanc-val ${eh?'entrada':'saida'}">${eh?'+':'−'}${brl(Math.abs(l.valor))}</div>
        </div>
        <div class="swipe-actions">
          <button class="sw-btn sw-edit" onclick="editarLanc(${l.id})"><i class="bi bi-pencil"></i>Editar</button>
          <button class="sw-btn sw-del"  onclick="excluirLanc(${l.id})"><i class="bi bi-trash"></i>Excluir</button>
        </div>
        <div class="edit-form" id="ef-${l.id}">
          <input class="edit-input" id="ei-desc-${l.id}" type="text" placeholder="Descrição">
          <input class="edit-input" id="ei-val-${l.id}"  type="number" inputmode="decimal" placeholder="Valor" style="max-width:88px;">
          <button class="edit-save" onclick="salvarEdit(${l.id})"><i class="bi bi-check-lg"></i></button>
          <button class="edit-cancel" onclick="cancelarEdit(${l.id})"><i class="bi bi-x"></i></button>
        </div>
      </div>`;
  }).join('');
}

// ── Swipe ─────────────────────────────────────────────────────────────────────
const sX={};
function swipeStart(e,id){ sX[id]=e.touches[0].clientX; }
function swipeMove(e,id){
  const dx=e.touches[0].clientX-(sX[id]||0);
  if(dx<-10){ const el=document.getElementById('si-'+id); if(el) el.style.transform=`translateX(${Math.max(dx,-128)}px)`; }
}
function swipeEnd(e,id){
  const dx=e.changedTouches[0].clientX-(sX[id]||0);
  const el=document.getElementById('si-'+id); if(!el) return;
  if(dx<-60){ el.style.transform='translateX(-128px)'; document.querySelectorAll('.swipe-item').forEach(o=>{ if(o.id!=='si-'+id) o.style.transform=''; }); }
  else { el.style.transform=''; }
}

// ── Editar inline ─────────────────────────────────────────────────────────────
function editarLanc(id){
  const si=document.getElementById('si-'+id); if(si) si.style.transform='';
  document.getElementById('ei-desc-'+id).value=si?si.dataset.desc:'';
  document.getElementById('ei-val-'+id).value=si?si.dataset.valor:'';
  document.getElementById('ef-'+id).classList.add('open');
}
function cancelarEdit(id){ document.getElementById('ef-'+id).classList.remove('open'); }
async function salvarEdit(id){
  const desc=document.getElementById('ei-desc-'+id).value.trim();
  const val=parseFloat(document.getElementById('ei-val-'+id).value||0);
  if(!desc||!val){ showToast('Preencha os campos.','danger'); return; }
  try {
    const d=await fpFetchJSON(`/api/lancamento/${id}/editar`,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':CSRF},credentials:'same-origin',body:JSON.stringify({descricao:desc,valor_reais:val})});
    if(d.ok){
      if (d.queued) {
        showToast(d.message || 'Edição guardada na fila offline.','success');
        updatePendingQueueState((pendingQueueCount || 0) + 1, { silent: true });
        cancelarEdit(id);
      } else {
        showToast('Atualizado ✓','success'); snapshot=null; carregarSnapshot('hoje');
      }
    }
    else showToast(d.erro||'Erro.','danger');
  } catch(e){ showToast(handleRequestError(e, 'Erro ao atualizar lançamento.'),'danger'); }
}

// ── Excluir ───────────────────────────────────────────────────────────────────
async function excluirLanc(id){
  const si=document.getElementById('si-'+id); if(si) si.style.transform='';
  if(!confirm('Excluir este lançamento?')) return;
  try {
    const r=await fpFetch(`/deletar_lancamento/${id}`,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-CSRFToken':CSRF},credentials:'same-origin',redirect:'follow',body:`csrf_token=${encodeURIComponent(CSRF)}`});
    const payload = await readResponsePayload(r, 'Erro ao excluir lançamento.');
    if(payload.kind === 'json' && payload.data && payload.data.queued){
      showToast(payload.data.message || 'Exclusão guardada na fila offline.','success');
      updatePendingQueueState((pendingQueueCount || 0) + 1, { silent: true });
    }
    else if(r.ok||r.redirected){ showToast('Excluído ✓','success'); snapshot=null; carregarSnapshot('hoje'); }
    else showToast('Erro ao excluir.','danger');
  } catch(e){ showToast(handleRequestError(e, 'Erro ao excluir lançamento.'),'danger'); }
}

// ── Menu / Drawer ─────────────────────────────────────────────────────────────
function abrirMenu(){ document.getElementById('side-drawer').classList.add('open'); document.getElementById('drawer-overlay').classList.add('open'); }
function fecharMenu(){ document.getElementById('side-drawer').classList.remove('open'); document.getElementById('drawer-overlay').classList.remove('open'); }



(function(){
  if(IS_PWA) return;
  if(localStorage.getItem('pwa_dismissed')||localStorage.getItem('pwa_installed')) return;
  var dp;
  window.addEventListener('beforeinstallprompt', e=>{
    e.preventDefault(); dp=e;
    document.getElementById('pwa-bar').classList.add('show');
    document.getElementById('btn-pwa-install').addEventListener('click',()=>{
      dp.prompt();
      dp.userChoice.then(r=>{ if(r.outcome==='accepted') localStorage.setItem('pwa_installed','1'); document.getElementById('pwa-bar').classList.remove('show'); dp=null; });
    });
  });
  window.addEventListener('appinstalled',()=>{ localStorage.setItem('pwa_installed','1'); document.getElementById('pwa-bar').classList.remove('show'); });
})();
