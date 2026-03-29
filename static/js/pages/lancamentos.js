/* static/js/pages/lancamentos.js
   Lógica do formulário e extrato de lançamentos.
   Dados do servidor (moedaPadrao, meioPrefill, recPrefill)
   são injetados pelo template via window.FP_DATA_LANCAMENTOS.
*/

function sincronizarDatas() {
    const box = document.getElementById('boxDatasAvancadas');
    if (box && box.style.display === 'none') {
        const d = document.getElementById('data_principal').value;
        const venc = document.getElementById('inputVencimento');
        const pag  = document.getElementById('inputDataPagamento');
        if (venc) venc.value = d;
        if (pag)  pag.value  = d;
    }
}

function autoConfigurarEstado() {
    const meio = document.getElementById('meio_pagamento').value;
    const sel  = document.getElementById('selectRealizado');
    const ip   = document.getElementById('inputParcelas');
    if (meio.startsWith('cartao_')) {
        sel.value = 'NAO';
    } else if (meio.startsWith('conta_')) {
        sel.value = 'SIM';
        if (ip) ip.value = '1';
    } else {
        if (ip) ip.value = '1';
    }
    toggleDataPagamento();
}

function toggleDataPagamento() {
    const realizado = document.getElementById('selectRealizado').value;
    const divData   = document.getElementById('divDataPagamento');
    const inputData = document.getElementById('inputDataPagamento');
    if (realizado === 'SIM') {
        if (divData) divData.classList.remove('opacity-50');
        if (inputData && !inputData.value) inputData.value = document.getElementById('data_principal').value;
    } else {
        if (divData) divData.classList.add('opacity-50');
        if (inputData) inputData.value = '';
    }
}

function toggleDatasAvancadas() {
    const box = document.getElementById('boxDatasAvancadas');
    if(box) {
        box.style.display = (box.style.display === 'none') ? 'block' : 'none';
        if (box.style.display === 'none') sincronizarDatas();
    }
}

async function carregarSubcategorias(selectEl) {
    const opt = selectEl.options[selectEl.selectedIndex];
    if(opt && opt.dataset.tipo) {
        if(opt.dataset.tipo === 'Receita') document.getElementById('t_receita').checked = true;
        else document.getElementById('t_despesa').checked = true;
        sincronizarCorForm();
    }

    const idCat = document.getElementById('id_categoria').value;
    const sel   = document.getElementById('id_subcategoria');
    if(!sel) return;
    sel.disabled = true;
    sel.innerHTML = '<option value="">Consultando base...</option>';
    
    if (!idCat) {
        sel.innerHTML = '<option value="">Depende da classificação principal...</option>';
        return;
    }
    
    try {
        const subs = await (await fpFetchJSON(`/api/subcategorias/${idCat}`));
        sel.innerHTML = '<option value="">Geral</option>';
        const escHTML = s => String(s||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
        (subs || []).forEach(s => { sel.innerHTML += `<option value="${s.id}">${escHTML(s.nome)}</option>`; });
        sel.disabled = false;
    } catch (e) {
        sel.innerHTML = '<option value="">Erro de conexão.</option>';
    }
}

function sincronizarCorForm() {
    const btnSalvar = document.getElementById('btnSalvarPrincipal');
    const iconeSinal = document.getElementById('btnSalvarPrincipal').querySelector('.bi');
    if(!btnSalvar) return;
    
    if(document.getElementById('t_receita').checked) {
        btnSalvar.style.backgroundColor = 'var(--receita)';
        btnSalvar.style.borderColor = 'var(--receita)';
        if(iconeSinal) iconeSinal.className = 'bi bi-arrow-up-circle-fill me-2';
    } else {
        btnSalvar.style.backgroundColor = 'var(--brand)';
        btnSalvar.style.borderColor = 'var(--brand)';
        if(iconeSinal) iconeSinal.className = 'bi bi-check2-circle me-2';
    }
}

const descInput = document.getElementById('inputDescricao');
const fornecedorInput = document.getElementById('cliente_fornecedor');
const badge = document.getElementById('cat-sugestao-badge');
let lastSuggestedId = null;

async function pedirSugestaoIA() {
    const catSeletor = document.getElementById('id_categoria');
    if (!catSeletor || catSeletor.value) return;
    
    const desc = (descInput?.value || '').trim();
    const forn = (fornecedorInput?.value || '').trim();
    if ((desc.length + forn.length) < 3) return;
    
    try {
        const tipoAtualIA = document.getElementById('t_receita')?.checked ? 'receita' : 'gasto';
        const req = await fpFetchJSON(`/api/sugerir_categoria?descricao=${encodeURIComponent(desc)}&fornecedor=${encodeURIComponent(forn)}&tipo_lancamento=${encodeURIComponent(tipoAtualIA)}`);
        const res = await req.json();
        
        if (!res?.id_categoria) { 
            if (badge) badge.classList.add('d-none'); 
            return; 
        }
        
        if (res.auto_aprovavel || (Number(res.confianca || 0) >= 0.9 && res.id_categoria !== lastSuggestedId)) {
            await aceitarSugestaoIA(res.id_categoria, res.id_subcategoria || null, true);
            return;
        }

        if (badge && res.id_categoria !== lastSuggestedId) {
            const conf = Math.round((res.confianca || 0) * 100);
            const escL = s => String(s||'').replace(/&/g,"&amp;").replace(/</g,"&lt;");
            
            badge.innerHTML = `
                <div class="d-flex justify-content-between align-items-center">
                    <span><i class="bi bi-robot me-1" style="color:var(--brand);"></i> IA sugere: <strong>${escL(res.nome_categoria)}</strong> <small class="text-muted">(${conf}%${res.nome_subcategoria ? ' · ' + escL(res.nome_subcategoria) : ''})</small></span>
                    <button type="button" class="btn btn-sm btn-brand fw-bold py-0" onclick="aceitarSugestaoIA(${res.id_categoria}, ${res.id_subcategoria || 'null'})">Aplicar</button>
                </div>`;
            badge.classList.remove('d-none');
        }
    } catch (e) {}
}

window.aceitarSugestaoIA = async function(idCat, idSub, auto = false) {
    const catSel = document.getElementById('id_categoria');
    if(catSel) {
        catSel.value = idCat;
        await carregarSubcategorias(catSel);
        const subSel = document.getElementById('id_subcategoria');
        if(idSub && subSel) subSel.value = String(idSub);
        lastSuggestedId = idCat;
        
        badge.innerHTML = auto ? '<i class="bi bi-check-circle-fill me-1 text-success"></i>Categoria aplicada automaticamente.' : '<i class="bi bi-check-circle-fill me-1 text-success"></i>Categoria aplicada com sucesso!';
        setTimeout(() => badge.classList.add('d-none'), 2000);
    }
};

let toIA;
if(descInput) descInput.addEventListener('input', () => { clearTimeout(toIA); toIA = setTimeout(pedirSugestaoIA, 600); });
if(fornecedorInput) fornecedorInput.addEventListener('input', () => { clearTimeout(toIA); toIA = setTimeout(pedirSugestaoIA, 600); });

async function verificarCambio() {
    const ms = document.getElementById('moeda_selector');
    const hint = document.getElementById('moeda-hint');
    if(!ms || !hint) return;
    
    if(ms.value === window.FP_DATA_LANCAMENTOS.moedaPadrao) {
        hint.classList.add('d-none'); return;
    }
    
    hint.classList.remove('d-none');
    hint.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Verificando PTAX / BCB...';
    
    try {
        const r = await fpFetchJSON(`/api/moedas/cotacao/${ms.value}`);
        const d = await r.json();
        if(d.taxa) {
            hint.innerHTML = `<i class="bi bi-globe-americas me-1"></i>Conversão comercial: 1 ${ms.value} = R$ ${d.taxa.toFixed(2)}`;
        } else {
            hint.innerHTML = 'Sistema de câmbio indisponível no momento.';
        }
    } catch(e) { hint.innerHTML = ''; }
}

(function(){
    const chkAll = document.getElementById('check-all');
    const bLote = document.getElementById('barra-lote');
    const lCount = document.getElementById('lote-count');
    const btnDes = document.getElementById('btn-deselect-all');
    const bulkCat = document.getElementById('bulk-id-categoria');
    const bulkSub = document.getElementById('bulk-id-subcategoria');

    function selectedIds(){
        return Array.from(document.querySelectorAll('.lote-check:checked')).map(cb => cb.value);
    }
    function fillContainer(id, ids){
        const el = document.getElementById(id);
        if(!el) return;
        el.innerHTML = ids.map(v => `<input type="hidden" name="ids" value="${v}">`).join('');
    }
    function syncForms(ids){
        fillContainer('hidden-ids-pagar', ids);
        fillContainer('hidden-ids-categoria', ids);
        fillContainer('hidden-ids-delete', ids);
    }
    function atualizar() {
        const ids = selectedIds();
        const num = ids.length;
        syncForms(ids);
        if(bLote) {
            if(num > 0) { bLote.classList.remove('d-none'); bLote.classList.add('d-flex'); }
            else { bLote.classList.add('d-none'); bLote.classList.remove('d-flex'); }
        }
        if(lCount) lCount.textContent = num + ' item(ns) selecionado(s)';
    }

    async function carregarSubBulk(){
        if(!bulkCat || !bulkSub) return;
        const cat = bulkCat.value;
        bulkSub.innerHTML = '<option value="">Subcategoria</option>';
        bulkSub.disabled = true;
        if(!cat) return;
        try {
            const resp = await fpFetchJSON(`/api/subcategorias/${cat}`);
            const data = await resp.json();
            (data || []).forEach(s => {
                const opt = document.createElement('option');
                opt.value = s.id;
                opt.textContent = s.nome;
                bulkSub.appendChild(opt);
            });
            bulkSub.disabled = false;
        } catch(e) { bulkSub.disabled = true; }
    }

    document.querySelectorAll('.lote-check').forEach(cb => cb.addEventListener('change', atualizar));
    if(chkAll) {
        chkAll.addEventListener('change', function() {
            document.querySelectorAll('.lote-check').forEach(cb => cb.checked = this.checked);
            atualizar();
        });
    }
    if(btnDes) {
        btnDes.addEventListener('click', function() {
            document.querySelectorAll('.lote-check').forEach(cb => cb.checked = false);
            if(chkAll) chkAll.checked = false;
            atualizar();
        });
    }
    bulkCat?.addEventListener('change', carregarSubBulk);

    document.getElementById('form-pagar-lote')?.addEventListener('submit', function(e) {
        const num = selectedIds().length;
        if(num === 0) { e.preventDefault(); return; }
        if(!confirm(`Confirma a baixa de ${num} lançamento(s) selecionado(s)?`)) e.preventDefault();
    });
    document.getElementById('form-categoria-lote')?.addEventListener('submit', function(e) {
        const num = selectedIds().length;
        if(num === 0 || !bulkCat?.value) { e.preventDefault(); return; }
        if(!confirm(`Confirma a reclassificação de ${num} lançamento(s) selecionado(s)?`)) e.preventDefault();
    });
    document.getElementById('form-deletar-lote')?.addEventListener('submit', function(e) {
        const num = selectedIds().length;
        if(num === 0) { e.preventDefault(); return; }
        if(!confirm(`Confirma a exclusão de ${num} lançamento(s)? Você poderá desfazer logo em seguida.`)) e.preventDefault();
    });
    document.querySelectorAll('.btn-confirm-delete').forEach(btn => btn.addEventListener('click', function(e){
        const msg = this.getAttribute('data-confirm-text') || 'Confirma a exclusão deste lançamento?';
        if(!confirm(msg)) e.preventDefault();
    }));
    document.querySelectorAll('.quick-model-btn').forEach(btn => btn.addEventListener('click', function(){
        const desc = this.dataset.descricao || '';
        const valor = this.dataset.valor || '';
        const meio = this.dataset.meio || '';
        const categoria = this.dataset.categoria || '';
        document.getElementById('formLancamento')?.scrollIntoView({behavior:'smooth', block:'start'});
        const formSec = document.getElementById('formLancamento');
        if(formSec && formSec.style.display === 'none') formSec.style.display = 'block';
        const descEl = document.getElementById('inputDescricao');
        const valorEl = document.getElementById('inputValor');
        const meioEl = document.getElementById('meio_pagamento');
        const catEl = document.getElementById('id_categoria');
        if(descEl) descEl.value = desc;
        if(valorEl) valorEl.value = valor;
        if(meioEl) meioEl.value = meio;
        if(catEl && categoria) {
            catEl.value = categoria;
            carregarSubcategorias(catEl);
        }
        autoConfigurarEstado();
        descEl?.focus();
    }));
    atualizar();
})();

document.addEventListener('DOMContentLoaded', () => {
    const dt = document.getElementById('data_principal');
    if(dt && !dt.value) { dt.value = localDateStr(); sincronizarDatas(); }
    const meioPrefill = window.FP_DATA_LANCAMENTOS.meioPrefill;
    const recPrefill = window.FP_DATA_LANCAMENTOS.recPrefill;
    if (meioPrefill) {
      const meioEl = document.getElementById('meio_pagamento');
      if (meioEl) meioEl.value = meioPrefill;
    }
    if (recPrefill) {
      const recEl = document.getElementById('periodicidade_recorrencia');
      if (recEl) recEl.value = recPrefill;
    }
    autoConfigurarEstado();
});

document.getElementById('btn-parse-texto')?.addEventListener('click', async function() {
  const input = document.getElementById('texto-natural-input');
  const texto = input.value.trim();
  if (!texto) return;
  this.disabled = true;
  document.getElementById('btn-parse-icon').innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
  try {
    // 1) Analisa o texto
    const rAnalise = await fpFetchJSON('/api/lancar-texto/analisar', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': (document.querySelector('input[name="csrf_token"]')?.value || document.querySelector('meta[name="csrf-token"]')?.content || '')  /* BUG-024 FIX */},
      body: JSON.stringify({texto})
    });
    const analise = await rAnalise.json();
    if (!analise || !analise.valor) {
      showToast(analise.erro || 'A IA não interpretou a frase. Seja mais detalhado.', 'warning'); /* FIX-BUG-09 */
      return;
    }
    // 2) Salva o lançamento analisado
    const rSalvar = await fpFetchJSON('/api/lancar-texto/salvar', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': (document.querySelector('input[name="csrf_token"]')?.value || document.querySelector('meta[name="csrf-token"]')?.content || '')  /* BUG-024 FIX */},
      body: JSON.stringify({
        descricao: analise.descricao,
        valor: analise.valor,
        data: analise.data,
        id_categoria: analise.id_categoria,
        meio_pagamento: analise.meio_pagamento,
        parcelas: analise.parcelas || 1,
        periodicidade_recorrencia: analise.periodicidade_recorrencia || '',
        debito_automatico: !!analise.debito_automatico
      })
    });
    const d = await rSalvar.json();
    if (d.ok) {
      const valorFmt = new Intl.NumberFormat('pt-BR', {style:'currency', currency:'BRL'}).format(Math.abs((analise.valor || 0) / 100));
      document.getElementById('texto-natural-msg').innerHTML = `<i class="bi bi-check-circle-fill me-2"></i>Processamento concluído! Registrou <strong>${analise.descricao}</strong> no valor de ${valorFmt}.`;
      document.getElementById('texto-natural-result').classList.remove('d-none');
      input.value = '';
      setTimeout(() => location.reload(), 1500);
    } else {
      showToast(d.erro || 'Erro ao salvar o lançamento.', 'danger'); /* FIX-BUG-09 */
    }
  } catch(e) { showToast(e.message || 'Erro na comunicação com a API.', 'danger'); /* FIX-BUG-09 */ }
  finally {
    this.disabled = false;
    document.getElementById('btn-parse-icon').innerHTML = '<i class="bi bi-send-fill"></i>';
  }
});



/* ── Categorizar com IA (Etapa 4) ── */
var _sugestoesIA = [];

window.abrirCategorizarIA = async function() {
  _sugestoesIA = [];
  const modal = new bootstrap.Modal(document.getElementById('modalCategorizarIA'));
  modal.show();
  const conteudo = document.getElementById('categorizarIAConteudo');
  const info     = document.getElementById('categorizarIAInfo');
  const btnSalv  = document.getElementById('btnSalvarCategorizacao');
  conteudo.innerHTML = '<div class="text-center py-5"><div class="spinner-border" style="color:var(--brand);"></div><div class="text-muted small mt-2">Analisando lançamentos sem categoria...</div></div>';
  info.textContent = '';
  btnSalv.style.display = 'none';
  try {
    const resp = await fpFetchJSON('/api/ia/categorizar-lote', {
      method: 'POST',
      headers: {'Content-Type':'application/json', 'X-CSRFToken': getCsrfToken()},
      credentials: 'same-origin',
      body: JSON.stringify({}),
    });
    const data = await resp.json();
    if (!data.ok || !data.sugestoes || !data.sugestoes.length) {
      conteudo.innerHTML = '<div class="alert alert-info"><i class="bi bi-info-circle me-2"></i>'
        + (data.mensagem || 'Nenhum lançamento sem categoria encontrado.') + '</div>';
      return;
    }
    _sugestoesIA = data.sugestoes;
    let html = '<div class="mb-2 d-flex align-items-center gap-2">'
      + '<input type="checkbox" id="cat-ia-check-all" class="form-check-input" checked onchange="toggleTodosCatIA(this.checked)">'
      + '<label for="cat-ia-check-all" class="small fw-bold mb-0">Marcar / desmarcar todos</label>'
      + '</div><div class="table-responsive"><table class="table table-sm align-middle mb-0"><thead><tr>'
      + '<th style="width:32px;"></th><th>Descrição</th><th>Categoria sugerida</th>'
      + '</tr></thead><tbody>';
    const _escH_ia = s => String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    data.sugestoes.forEach(function(s) {
      const sub = s.sub_nome ? ' <span class="badge text-bg-light border ms-1" style="font-size:.65rem;">' + _escH_ia(s.sub_nome) + '</span>' : '';
      html += `<tr><td><input type="checkbox" class="form-check-input cat-ia-check" data-id="${s.id}" checked></td>
        <td class="small" style="max-width:260px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${_escH_ia(s.descricao)}">${_escH_ia(s.descricao)}</td>
        <td><span class="fw-semibold" style="color:var(--brand);">${_escH_ia(s.cat_nome)}</span>${sub}</td></tr>`;
    });
    html += '</tbody></table></div>';
    const naoClass = data.nao_classificados || 0;
    if (naoClass > 0) {
      html += `<div class="mt-2 small text-muted"><i class="bi bi-info-circle me-1"></i>${naoClass} lançamento(s) sem classificação (descrição muito genérica).</div>`;
    }
    conteudo.innerHTML = html;
    info.textContent = data.sugestoes.length + ' sugestão(ões) para revisar';
    btnSalv.style.display = '';
  } catch(e) {
    conteudo.innerHTML = '<div class="alert alert-danger"><i class="bi bi-x-circle me-2"></i>Erro ao comunicar com a IA. Tente novamente.</div>';
  }
};

window.toggleTodosCatIA = function(checked) {
  document.querySelectorAll('.cat-ia-check').forEach(function(cb) { cb.checked = checked; });
};

window.salvarCategorizacao = async function() {
  const checks = document.querySelectorAll('.cat-ia-check:checked');
  if (!checks.length) { showToast('Selecione pelo menos um lançamento.', 'warning'); return; }
  const ids_marcados = new Set([...checks].map(cb => parseInt(cb.dataset.id)));
  const itens = _sugestoesIA
    .filter(s => ids_marcados.has(s.id))
    .map(s => ({id: s.id, id_categoria: s.id_categoria, id_subcategoria: s.id_subcategoria || null}));
  const btn = document.getElementById('btnSalvarCategorizacao');
  const orig = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Salvando...';
  try {
    const resp = await fpFetchJSON('/api/ia/categorizar-lote/salvar', {
      method: 'POST',
      headers: {'Content-Type':'application/json', 'X-CSRFToken': getCsrfToken()},
      credentials: 'same-origin',
      body: JSON.stringify({itens}),
    });
    const data = await resp.json();
    if (data.ok) {
      bootstrap.Modal.getInstance(document.getElementById('modalCategorizarIA'))?.hide();
      showToast(data.salvos + ' lançamento(s) categorizados!', 'success');
      setTimeout(function() { window.location.reload(); }, 900);
    } else {
      showToast(data.mensagem || 'Erro ao salvar.', 'danger');
    }
  } catch(e) {
    showToast('Erro de comunicação.', 'danger');
  } finally {
    btn.disabled = false;
    btn.innerHTML = orig;
  }
};
