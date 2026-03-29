/* Extraído de templates/orcamento.html */

const CSRF = getCsrfToken();
(function () {

  document.querySelectorAll('.btn-sugestao-pred').forEach(btn => {
    btn.addEventListener('click', async function () {
      const catId  = this.dataset.catId;
      const mes    = this.dataset.mes;
      const target = document.getElementById(this.dataset.target);
      if (!target) return;

      const origHtml = this.innerHTML;
      this.disabled = true;
      this.innerHTML = '<span class="spinner-border spinner-border-sm" style="color:var(--brand);"></span>';

      try {
        const resp = await fpFetchJSON(`/api/orcamento/sugestao_preditiva?cat_id=${catId}&mes=${mes}`, { headers: { 'X-CSRFToken': CSRF } });
        const data = await resp.json();
        
        if (data.ok && data.valor_reais > 0) {
          const formatted = data.valor_reais.toFixed(2).replace('.', ',');
          target.value = formatted;
          target.dispatchEvent(new Event('input'));
          
          target.style.transition = 'all 0.3s ease';
          target.style.backgroundColor = 'var(--receita-bg)';
          target.style.color = 'var(--receita)';
          setTimeout(() => {
              target.style.backgroundColor = '';
              target.style.color = '';
          }, 1500);
          
          showToast('Projeção Neural aplicada: R$ ' + formatted, 'success');
        } else {
          showToast('Histórico de transações insuficiente para gerar projeção algorítmica.', 'warning');
        }
      } catch (e) {
        showToast('Falha de comunicação com o servidor preditivo.', 'danger');
      } finally {
        this.disabled = false;
        this.innerHTML = origHtml;
      }
    });
  });
})();

// F2 - Preview modal antes de aplicar IA em lote
async function abrirPreviewIA(mes) {
  const modal = new bootstrap.Modal(document.getElementById('modalPreviewIA'));
  modal.show();
  const container = document.getElementById('previewIAConteudo');
  try {
    const resp = await fpFetchJSON(`/api/orcamento/preview_ia?mes=${mes}`, { headers: {'X-CSRFToken': CSRF} });
    const data = await resp.json();
    if (!data.ok || !data.sugestoes.length) {
      container.innerHTML = '<div class="alert alert-warning">Histórico insuficiente para projeção.</div>';
      return;
    }
    const _brl = v => 'R$ ' + v.toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    let html = '<div class="table-responsive"><table class="table table-sm align-middle"><thead><tr>'
      + '<th>Categoria</th><th class="text-end">Sugestão IA</th>'
      + '<th class="text-end d-none d-md-table-cell">Mês -1</th>'
      + '<th class="text-end d-none d-md-table-cell">Mês -2</th>'
      + '<th class="text-end d-none d-md-table-cell">Mês -3</th>'
      + '</tr></thead><tbody>';
    data.sugestoes.forEach(function(s) {
      const trend = s.historico_3m[0] > 0 && s.sugestao_reais > s.historico_3m[0]
        ? '<i class="bi bi-arrow-up-short text-danger"></i>'
        : '<i class="bi bi-arrow-down-short text-success"></i>';
      html += `<tr>
        <td class="fw-bold">${s.nome}</td>
        <td class="text-end fw-black" style="color:var(--brand);">${trend}${_brl(s.sugestao_reais)}</td>
        <td class="text-end text-muted small d-none d-md-table-cell">${s.historico_3m[0] ? _brl(s.historico_3m[0]) : '—'}</td>
        <td class="text-end text-muted small d-none d-md-table-cell">${s.historico_3m[1] ? _brl(s.historico_3m[1]) : '—'}</td>
        <td class="text-end text-muted small d-none d-md-table-cell">${s.historico_3m[2] ? _brl(s.historico_3m[2]) : '—'}</td>
      </tr>`;
    });
    html += '</tbody></table></div>';
    container.innerHTML = html;
  } catch(e) {
    container.innerHTML = '<div class="alert alert-danger">Erro ao carregar prévia.</div>';
  }
}
  // F2 - Projetar com IA: abre modal com prévia dos valores antes de aplicar
  window.abrirPreviewIA = async function(mes) {
    const modal = new bootstrap.Modal(document.getElementById('modalPreviewIA'));
    modal.show();
    const conteudo = document.getElementById('previewIAConteudo');
    conteudo.innerHTML = '<div class="text-center py-4"><div class="spinner-border" style="color:var(--brand);"></div><div class="text-muted small mt-2">Analisando histórico dos últimos 3 meses...</div></div>';
    try {
      const resp = await fpFetchJSON(`/api/orcamento/preview_ia?mes=${mes}`, { headers: {'X-CSRFToken': CSRF} });
      const data = await resp.json();
      if (!data.ok || !data.sugestoes || !data.sugestoes.length) {
        conteudo.innerHTML = '<div class="alert alert-info"><i class="bi bi-info-circle me-2"></i>Histórico insuficiente. Registre pelo menos 1 mês de dados para gerar projeções.</div>';
        return;
      }
      let html = '<div class="table-responsive"><table class="table table-sm align-middle"><thead><tr><th>Categoria</th><th class="text-end">Média 3M</th><th class="text-end">Sugestão</th><th class="text-end">Confiança</th></tr></thead><tbody>';
      data.sugestoes.forEach(r => {
        html += `<tr><td class="fw-semibold">${r.nome}</td><td class="text-end">R$ ${r.media_3m_reais.toFixed(2).replace('.',',')}</td><td class="text-end fw-bold" style="color:var(--brand);">R$ ${r.sugestao_reais.toFixed(2).replace('.',',')}</td><td class="text-end">${r.confianca}%</td></tr>`;
      });
      html += '</tbody></table></div>';
      html += `<div class="mt-3 p-3 rounded-3 fw-bold text-center" style="background:var(--brand-lt);color:var(--brand);">Total projetado: R$ ${data.total_sugerido_reais.toFixed(2).replace('.',',')} / mês</div>`;
      if (data.analise_ia) {
        const _safe_analise = (typeof DOMPurify !== "undefined") ? DOMPurify.sanitize(data.analise_ia) : data.analise_ia;
        html += `<div class="mt-3 p-3 rounded-3" style="background:var(--surface-2);border:1px solid var(--border);">${_safe_analise}</div>`;
      }
      conteudo.innerHTML = html;
    } catch(e) {
      conteudo.innerHTML = '<div class="alert alert-danger">Erro ao calcular projeção. Tente novamente.</div>';
    }
  };


  // F3 - Wizard de Orçamento 3 Passos
  const WZ = {
    passo: 1,
    renda: 0,
    cats: [],   // {id, nome, pct_sugerido, valor_manual}
    mes: document.querySelector('input[name="mes"]')?.value || ''
  };

  window.abrirWizard = function() {
    WZ.passo = 1; WZ.renda = 0; WZ.cats = [];
    wzRenderPasso();
    new bootstrap.Modal(document.getElementById('modalWizard')).show();
  };

  function wzRenderPasso() {
    [1,2,3].forEach(i => {
      const el = document.querySelector('.wz-step[data-step="'+i+'"]');
      if (!el) return;
      el.style.background = i === WZ.passo ? 'var(--brand)' : 'var(--surface-2)';
      el.style.color = i === WZ.passo ? '#fff' : 'var(--text-2)';
    });
    document.getElementById('wz-passo1').style.display = WZ.passo === 1 ? '' : 'none';
    document.getElementById('wz-passo2').style.display = WZ.passo === 2 ? '' : 'none';
    document.getElementById('wz-passo3').style.display = WZ.passo === 3 ? '' : 'none';
    document.getElementById('wz-btn-voltar').style.display = WZ.passo > 1 ? '' : 'none';
    document.getElementById('wz-btn-avancar').style.display = WZ.passo < 3 ? '' : 'none';
    document.getElementById('wz-btn-aplicar').style.display = WZ.passo === 3 ? '' : 'none';
  }

  window.wzAvancar = function() {
    if (WZ.passo === 1) {
      const rendaStr = document.getElementById('wz-renda').value.replace(/\./g,'').replace(',','.');
      WZ.renda = parseFloat(rendaStr) || 0;
      if (WZ.renda < 100) { showToast('Informe uma renda válida para o orçamento.', 'warning'); return; } /* FIX-BUG-15 */
      // Regra 50/30/20: Necessidades=50%, Desejos=30%, Poupança=20%
      WZ.cats = [
        {id:null, nome:'🏠 Moradia (Aluguel/Financiamento)',    pct:0.30, valor: Math.round(WZ.renda*0.30*100)},
        {id:null, nome:'🛒 Alimentação',                        pct:0.12, valor: Math.round(WZ.renda*0.12*100)},
        {id:null, nome:'🚗 Transporte',                         pct:0.10, valor: Math.round(WZ.renda*0.10*100)},
        {id:null, nome:'❤️ Saúde',                              pct:0.08, valor: Math.round(WZ.renda*0.08*100)},
        {id:null, nome:'🎓 Educação',                           pct:0.05, valor: Math.round(WZ.renda*0.05*100)},
        {id:null, nome:'📱 Assinaturas',                        pct:0.05, valor: Math.round(WZ.renda*0.05*100)},
        {id:null, nome:'🎭 Lazer',                              pct:0.05, valor: Math.round(WZ.renda*0.05*100)},
        {id:null, nome:'💸 Outras Despesas',                    pct:0.05, valor: Math.round(WZ.renda*0.05*100)},
        {id:null, nome:'📈 Poupança / Investimento',            pct:0.20, valor: Math.round(WZ.renda*0.20*100)},
      ];
      wzRenderPasso2();
    } else if (WZ.passo === 2) {
      wzRenderPasso3();
    }
    WZ.passo = Math.min(3, WZ.passo + 1);
    wzRenderPasso();
  };

  window.wzVoltar = function() {
    WZ.passo = Math.max(1, WZ.passo - 1);
    wzRenderPasso();
  };

  function wzRenderPasso2() {
    const container = document.getElementById('wz-cats');
    container.innerHTML = WZ.cats.map((c, i) => {
      const vr = (c.valor / 100).toFixed(2).replace('.',',');
      const pct = Math.round(c.pct * 100);
      return `<div class="col-12 col-md-6">
        <div class="p-3 rounded-3" style="background:var(--surface-2);border:1px solid var(--border);">
          <div class="fw-bold small mb-2">${c.nome}</div>
          <div class="d-flex align-items-center gap-2">
            <span class="text-muted small">${pct}%</span>
            <input type="text" class="form-control form-control-sm fw-bold text-end wz-val-input"
              data-idx="${i}" value="${vr}" inputmode="numeric"
              style="max-width:110px;" oninput="wzAtualizarValor(this)">
          </div>
        </div></div>`;
    }).join('');
  }

  window.wzAtualizarValor = function(el) {
    const i = parseInt(el.dataset.idx);
    const v = parseFloat(el.value.replace(/\./g,'').replace(',','.')) || 0;
    WZ.cats[i].valor = Math.round(v * 100);
  };

  function wzRenderPasso3() {
    const revisao = document.getElementById('wz-revisao');
    let total = 0;
    revisao.innerHTML = WZ.cats.map(c => {
      total += c.valor;
      const vr = (c.valor / 100).toFixed(2).replace('.',',');
      return `<div class="col-12 col-md-6">
        <div class="d-flex justify-content-between align-items-center p-3 rounded-3" style="background:var(--surface-2);border:1px solid var(--border);">
          <span class="fw-bold small">${c.nome}</span>
          <span class="fw-black" style="color:var(--brand);">R$ ${vr}</span>
        </div></div>`;
    }).join('');
    const pct_renda = WZ.renda > 0 ? Math.round((total/100 / WZ.renda)*100) : 0;
    const cor = pct_renda > 100 ? 'var(--despesa)' : pct_renda > 80 ? 'var(--pendente)' : 'var(--receita)';
    document.getElementById('wz-totais').innerHTML = `
      <div class="p-3 rounded-3 fw-bold text-center mt-2" style="background:var(--brand-lt);color:var(--brand);">
        Total orçado: R$ ${(total/100).toFixed(2).replace('.',',')} / mês
        <span class="ms-2 small" style="color:${cor};">(${pct_renda}% da renda)</span>
      </div>`;
  }

  // ── Sugerir com IA (Etapa 3) ────────────────────────────────────────────────
  var _sugestoesSalvas = []; // cache das sugestões carregadas

  window.abrirSugerirIA = async function(mes) {
    _sugestoesSalvas = [];
    const modal = new bootstrap.Modal(document.getElementById('modalSugerirIA'));
    modal.show();
    const conteudo = document.getElementById('sugerirIAConteudo');
    const totalLabel = document.getElementById('sugerirIATotalLabel');
    const btnUsar = document.getElementById('btnUsarTodasSugestoes');
    conteudo.innerHTML = '<div class="text-center py-5"><div class="spinner-border" style="color:var(--brand);"></div><div class="text-muted small mt-2">Analisando histórico dos últimos 3 meses...</div></div>';
    totalLabel.textContent = '';
    btnUsar.style.display = 'none';

    try {
      const resp = await fpFetchJSON('/api/ia/sugerir-orcamento', {
        method: 'POST',
        headers: {'Content-Type':'application/json','X-CSRFToken': CSRF},
        body: JSON.stringify({mes: mes}),
        credentials: 'same-origin',
      });
      const data = await resp.json();

      if (!data.ok || !data.sugestoes || !data.sugestoes.length) {
        const _orc_msg_el = document.createElement('div');
        _orc_msg_el.className = 'alert alert-info';
        _orc_msg_el.innerHTML = '<i class="bi bi-info-circle me-2"></i>';
        _orc_msg_el.appendChild(document.createTextNode(data.mensagem || 'Histórico insuficiente. Registre pelo menos 1 mês de lançamentos para gerar sugestões.'));
        conteudo.innerHTML = '';
        conteudo.appendChild(_orc_msg_el);
        return;
      }

      _sugestoesSalvas = data.sugestoes;

      const _brl = v => 'R$ ' + Number(v).toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');

      let html = '<div class="table-responsive"><table class="table table-sm align-middle mb-0"><thead><tr>'
        + '<th>Categoria</th>'
        + '<th class="text-end d-none d-md-table-cell">Média 3M</th>'
        + '<th class="text-end">Sugestão</th>'
        + '<th class="text-end small text-muted d-none d-md-table-cell">Critério</th>'
        + '<th></th>'
        + '</tr></thead><tbody>';

      data.sugestoes.forEach(function(s) {
        const alertaVar = s.variacao_alta ? ' <i class="bi bi-exclamation-triangle-fill text-warning ms-1" title="Gasto muito variável"></i>' : '';
        const jaDefinido = document.getElementById('orc-cat-input-' + s.id_categoria)?.value;
        const jaDefinidoHtml = jaDefinido ? ' <span class="badge text-bg-light border ms-1" style="font-size:.65rem;">atual: R$&nbsp;' + jaDefinido + '</span>' : '';
        html += `<tr id="sugestao-row-${s.id_categoria}">
          <td class="fw-semibold">${s.nome}${jaDefinidoHtml}</td>
          <td class="text-end text-muted small d-none d-md-table-cell">${_brl(s.media_3m_reais)}</td>
          <td class="text-end fw-bold" style="color:var(--brand);">${_brl(s.valor_sugerido_reais)}</td>
          <td class="text-end small text-muted d-none d-md-table-cell" style="max-width:180px;white-space:normal;">${s.justificativa || ''}${alertaVar}</td>
          <td class="text-end ps-2">
            <button type="button" class="btn btn-sm fw-bold px-3" style="background:var(--brand-lt);color:var(--brand);border:1px solid var(--brand-border);white-space:nowrap;"
              onclick="usarSugestao(${s.id_categoria}, ${s.valor_sugerido_reais}, this)">
              <i class="bi bi-check-lg me-1"></i>Usar
            </button>
          </td>
        </tr>`;
      });

      html += '</tbody></table></div>';
      html += `<div class="mt-3 p-3 rounded-3 fw-bold d-flex justify-content-between align-items-center" style="background:var(--brand-lt);color:var(--brand);border:1px solid var(--brand-border);">
        <span><i class="bi bi-sigma me-2"></i>Total projetado</span>
        <span>${_brl(data.total_sugerido_reais)} / mês</span>
      </div>`;

      conteudo.innerHTML = html;
      totalLabel.textContent = data.sugestoes.length + ' categoria(s) analisada(s)';
      btnUsar.style.display = '';

    } catch(e) {
      conteudo.innerHTML = '<div class="alert alert-danger"><i class="bi bi-x-circle me-2"></i>Erro ao calcular sugestões. Tente novamente.</div>';
    }
  };

  window.usarSugestao = function(catId, valorReais, btn) {
    const input = document.getElementById('orc-cat-input-' + catId);
    if (!input) {
      showToast('Campo da categoria não encontrado no formulário.', 'warning');
      return;
    }
    input.value = Number(valorReais).toFixed(2).replace('.', ',');
    input.dispatchEvent(new Event('input'));
    // Feedback visual no input
    input.style.transition = 'all 0.3s';
    input.style.background = 'var(--receita-bg)';
    input.style.color = 'var(--receita)';
    setTimeout(function() { input.style.background = ''; input.style.color = ''; }, 1500);
    // Feedback no botão
    const orig = btn.innerHTML;
    btn.innerHTML = '<i class="bi bi-check2-all me-1"></i>Aplicado';
    btn.disabled = true;
    btn.style.opacity = '0.6';
  };

  window.usarTodasSugestoes = function() {
    var aplicados = 0;
    _sugestoesSalvas.forEach(function(s) {
      const input = document.getElementById('orc-cat-input-' + s.id_categoria);
      if (input) {
        input.value = Number(s.valor_sugerido_reais).toFixed(2).replace('.', ',');
        input.dispatchEvent(new Event('input'));
        aplicados++;
      }
    });
    // Desabilita todos os botões "Usar"
    document.querySelectorAll('[id^="sugestao-row-"] button').forEach(function(b) {
      b.innerHTML = '<i class="bi bi-check2-all me-1"></i>Aplicado';
      b.disabled = true;
      b.style.opacity = '0.6';
    });
    bootstrap.Modal.getInstance(document.getElementById('modalSugerirIA'))?.hide();
    showToast(aplicados + ' sugestão(ões) aplicada(s). Clique em Gravar Parâmetros para salvar.', 'success');
  };

  window.aplicarProjecaoIA = async function(mes) {
    try {
      const resp = await fpFetchJSON('/api/orcamento/projetar-ia', {
        method: 'POST',
        headers: {'Content-Type':'application/json','X-CSRFToken':CSRF},
        body: JSON.stringify({mes_alvo: mes})
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.mensagem || 'Falha ao projetar orçamento.');
      data.sugestoes.forEach(function(s) {
        const target = document.getElementById('orc-cat-input-' + s.id_categoria);
        if (target) {
          target.value = s.sugestao_reais.toFixed(2).replace('.', ',');
          target.dispatchEvent(new Event('input'));
        }
      });
      bootstrap.Modal.getInstance(document.getElementById('modalPreviewIA'))?.hide();
      showToast('Sugestões aplicadas ao formulário. Clique em Gravar Parâmetros para confirmar.', 'success');
    } catch (e) {
      showToast(e.message || 'Falha ao aplicar projeção.', 'danger');
    }
  };

  window.wzAplicar = async function() {
    // Acha ids de categoria por nome aproximado nos selects existentes
    const selects = [...document.querySelectorAll('select.cat-select, [data-cat-id]')];
    const catMap = {};
    document.querySelectorAll('[data-cat-id]').forEach(el => {
      const label = el.closest('tr,div.card,.row')?.querySelector('.fw-bold');
      if (label) catMap[label.textContent.trim().substring(0,20).toLowerCase()] = el.dataset.catId;
    });

    const btn = document.getElementById('wz-btn-aplicar');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Aplicando...';

    let ok = 0;
    // FIX-BUG-WZ-04: resolve IDs das categorias pelo nome quando id é null
    const allInputs = document.querySelectorAll('[id^="orc-cat-input-"]');
    const idByName = {};
    allInputs.forEach(function(inp) {
      const row = inp.closest('tr') || inp.closest('.row') || inp.closest('div');
      const labelEl = row && (row.querySelector('.fw-bold') || row.querySelector('label'));
      if (labelEl) {
        const k = labelEl.textContent.trim().substring(0, 30).toLowerCase();
        const catId = inp.id.replace('orc-cat-input-', '');
        idByName[k] = catId;
      }
    });
    for (const c of WZ.cats) {
      if (!c.valor) continue;
      let catId = c.id;
      if (!catId) {
        // Tenta resolver pelo nome
        const nameKey = c.nome.replace(/[^\w\s]/g,'').trim().substring(0, 30).toLowerCase();
        catId = idByName[nameKey] || null;
        // Fallback: procura input pelo índice do nome via dataset
        if (!catId) {
          const match = [...allInputs].find(inp => {
            const row = inp.closest('tr') || inp.closest('.row') || inp.closest('div');
            const lbl = row && (row.querySelector('.fw-bold') || row.querySelector('label'));
            return lbl && lbl.textContent.toLowerCase().includes(c.nome.substring(2, 8).toLowerCase());
          });
          if (match) catId = match.id.replace('orc-cat-input-', '');
        }
      }
      if (!catId) continue;
      try {
        await fpFetchJSON('/api/orcamento/definir', {
          method: 'POST',
          headers: {'Content-Type':'application/json','X-CSRFToken':CSRF},
          body: JSON.stringify({mes: WZ.mes, id_categoria: catId, valor_centavos: c.valor})
        });
        ok++;
      } catch(_) {}
    }

    bootstrap.Modal.getInstance(document.getElementById('modalWizard'))?.hide();
    if (ok > 0) {
      showSpinner();
      location.reload();
    } else {
      showToast('Nenhuma categoria foi associada automaticamente. Use Projetar com IA para aplicar os valores.', 'warning'); /* FIX-BUG-15 */
      btn.disabled = false;
      btn.innerHTML = '<i class="bi bi-check-lg me-2"></i>Aplicar Orçamento';
    }
  };



// ── WIZARD GUIADO ─────────────────────────────────────────────────────────
function abrirWizard() {
  var modal = new bootstrap.Modal(document.getElementById('modalWizard'));
  modal.show();
}

var _wzStep = 1;
var _wzTotalSteps = 3;

function wzNext() {
  if (_wzStep < _wzTotalSteps) {
    document.getElementById('wz-step-' + _wzStep).style.display = 'none';
    _wzStep++;
    document.getElementById('wz-step-' + _wzStep).style.display = '';
    wzAtualizarIndicador();
  }
}

function wzBack() {
  if (_wzStep > 1) {
    document.getElementById('wz-step-' + _wzStep).style.display = 'none';
    _wzStep--;
    document.getElementById('wz-step-' + _wzStep).style.display = '';
    wzAtualizarIndicador();
  }
}

function wzAtualizarIndicador() {
  var ind = document.getElementById('wz-step-indicator');
  if (ind) ind.textContent = 'Passo ' + _wzStep + ' de ' + _wzTotalSteps;
}

// FIX-BUG-WZ-03: função wzAplicar duplicada removida — a versão async (window.wzAplicar) no bloco IIFE acima é a correta.

// Inicializa wizard ao abrir modal
document.addEventListener('DOMContentLoaded', function() {
  var wzEl = document.getElementById('modalWizard');
  if (wzEl) {
    wzEl.addEventListener('show.bs.modal', function() {
      _wzStep = 1;
      document.querySelectorAll('[id^="wz-step-"]').forEach(function(el) {
        el.style.display = 'none';
      });
      var first = document.getElementById('wz-step-1');
      if (first) first.style.display = '';
      wzAtualizarIndicador();
    });
  }
});
