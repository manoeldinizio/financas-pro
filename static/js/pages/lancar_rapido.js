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

// ── Utils ─────────────────────────────────────────────────────────────────────
const brlFmt = v => {
  const n = Math.abs(parseFloat(v)||0);
  return n.toFixed(2).replace('.',',').replace(/\B(?=(\d{3})+(?!\d))/g,'.');
};
const brl  = v => 'R$ ' + brlFmt(v);
const brlS = v => brlFmt(v);
const brlR = v => 'R$ ' + brlFmt(v);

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
  return (cents / 100).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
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
  const el = document.getElementById('ext-links-row');
  if(el) el.style.display = isTrf ? 'none' : 'flex';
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
  catSel = id;
  document.querySelectorAll('#cat-chips .cat-chip').forEach(c=>c.classList.remove('sel'));
  el.classList.add('sel');
  document.getElementById('quick-cat-select').value = id;
  carregarSubs(id);
}
function onSelectCat(val) {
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

async function sugerirIA(desc) {
  const chip = document.getElementById('ia-chip');
  const nomeEl = document.getElementById('ia-nome');
  if(!desc || desc.length < 3) { chip.classList.remove('show'); return; }

  const valor = parseMoneyInput(document.getElementById('quick-valor').value||0)||0;

  try {
    // 1ª cascata: regras manuais + histórico (rápido, sem IA)
    const params = new URLSearchParams({descricao: desc, valor: valor.toFixed(2)});
    const r1 = await fetch('/api/sugerir_categoria?' + params, {credentials:'same-origin'});
    if(r1.ok) {
      const d1 = await r1.json();
      if(d1.id_categoria && d1.nome_categoria) {
        iaSugCatId = d1.id_categoria;
        iaSugSubId = d1.id_subcategoria || null;
        const src = d1.confianca === 1.0 ? '📋' : '🕐';
        nomeEl.textContent = src + ' ' + (d1.trilha_categoria || d1.nome_categoria);
        chip.classList.add('show');
        return;
      }
    }
  } catch(e) {}

  try {
    // 2ª cascata: IA Gemini (só se habilitada no servidor)
    const r2 = await fetch('/api/ia/categorizar-lote', {
      method:'POST',
      headers:{'Content-Type':'application/json','X-CSRFToken':CSRF},
      credentials:'same-origin',
      body: JSON.stringify({descricao_avulsa: desc, valor: valor})
    });
    if(r2.ok) {
      const d2 = await r2.json();
      const sug = (d2.sugestoes||[])[0];
      if(sug && sug.id_categoria && sug.cat_nome) {
        iaSugCatId = sug.id_categoria;
        iaSugSubId = sug.id_subcategoria || null;
        nomeEl.textContent = '✦ ' + [sug.cat_nome, sug.sub_nome].filter(Boolean).join(' › ');
        chip.classList.add('show');
        return;
      }
    }
  } catch(e) {}

  chip.classList.remove('show');
}

function aceitarIA() {
  if(!iaSugCatId) {
    document.getElementById('ia-chip').classList.remove('show');
    return;
  }
  catSel = iaSugCatId;
  renderCatChips();
  document.getElementById('quick-cat-select').value = String(iaSugCatId);
  carregarSubs(iaSugCatId);
  const subSelEl = document.getElementById('quick-sub');
  if(subSelEl) subSelEl.value = iaSugSubId ? String(iaSugSubId) : '';
  document.getElementById('ia-chip').classList.remove('show');
  iaSugCatId = null;
  iaSugSubId = null;
}

// ── Init ──────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', ()=>{
  document.getElementById('quick-data').value = hj();
  document.getElementById('trf-data').value   = hj();
  bindMoneyMask('quick-valor');
  bindMoneyMask('trf-valor');
  setTipo('gasto');
  carregarSnapshot('header');

  document.getElementById('quick-desc').addEventListener('input', function(){
    clearTimeout(iaTimer);
    iaTimer = setTimeout(()=>sugerirIA(this.value.trim()), 600);
  });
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
    const r = await fetch('/api/quick/lancar',{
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
    const d = await r.json();
    if(d.ok) {
      const msg = d.parcelas>1 ? `${d.parcelas}x de ${brl(d.valor/d.parcelas)} ✓` : `Salvo: ${brl(d.valor)} ✓`;
      showToast(msg,'success');
      resetForm();
      snapshot = null;
      mudarAba('hoje');
    } else { showToast(d.mensagem||'Erro ao salvar.','danger'); }
  } catch(e) { showToast('Erro de conexão.','danger'); }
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
    const r = await fetch('/transferencias',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-CSRFToken':CSRF},credentials:'same-origin',redirect:'follow',body:body.toString()});
    if(r.ok||r.redirected) {
      showToast('Transferência realizada ✓','success');
      document.getElementById('trf-valor').value='';
      document.getElementById('trf-desc').value='';
      document.getElementById('trf-origem').value='';
      document.getElementById('trf-destino').value='';
      snapshot=null;
      setTipo('gasto');
      mudarAba('hoje');
    } else { showToast('Erro ao transferir.','danger'); }
  } catch(e) { showToast('Erro de conexão.','danger'); }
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
  ['lancar','hoje','mes'].forEach(a=>{
    document.getElementById('aba-'+a).classList.toggle('active', a===aba);
    document.getElementById('tab-'+a).classList.toggle('active', a===aba);
  });
  if((aba==='hoje'||aba==='mes')&&!snapshot) carregarSnapshot(aba);
  else if(snapshot) renderSnapshot(aba);
}

// ── Snapshot ──────────────────────────────────────────────────────────────────
async function carregarSnapshot(aba) {
  try {
    const r = await fetch('/api/quick/snapshot',{credentials:'same-origin'});
    if(!r.ok) return;
    const d = await r.json();
    if(d&&d.offline) showToast('Offline — dados do último acesso.','warning');
    snapshot = d;
    renderSnapshot(aba||'all');
  } catch(e) {}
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
    lista.innerHTML=`<div class="empty-st"><i class="bi bi-check-circle"></i>Nenhum lançamento hoje<p>Toque em ⚡ Lançar para registrar.</p></div>`;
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
    const r=await fetch(`/api/lancamento/${id}/editar`,{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':CSRF},credentials:'same-origin',body:JSON.stringify({descricao:desc,valor_reais:val})});
    const d=await r.json();
    if(d.ok){ showToast('Atualizado ✓','success'); snapshot=null; carregarSnapshot('hoje'); }
    else showToast(d.erro||'Erro.','danger');
  } catch(e){ showToast('Erro de conexão.','danger'); }
}

// ── Excluir ───────────────────────────────────────────────────────────────────
async function excluirLanc(id){
  const si=document.getElementById('si-'+id); if(si) si.style.transform='';
  if(!confirm('Excluir este lançamento?')) return;
  try {
    const r=await fetch(`/deletar_lancamento/${id}`,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded','X-CSRFToken':CSRF},credentials:'same-origin',redirect:'follow',body:`csrf_token=${encodeURIComponent(CSRF)}`});
    if(r.ok||r.redirected){ showToast('Excluído ✓','success'); snapshot=null; carregarSnapshot('hoje'); }
    else showToast('Erro ao excluir.','danger');
  } catch(e){ showToast('Erro de conexão.','danger'); }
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
