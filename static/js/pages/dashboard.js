/* static/js/pages/dashboard.js
   Lógica de gráficos e widgets do dashboard.
   Dados do servidor (donutLabels, trendRec/Desp, mes, csrf, etc.)
   são injetados pelo template via window.FP_DATA_DASHBOARD.
*/

// Constantes de Tema para os Gráficos
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const THEME = {
    green:    css('--receita')  || '#00A699',
    red:      css('--despesa')  || '#C13515',
    orange:   '#FC642D',
    purple:   css('--purple')   || '#7C3AED',
    brand:    css('--brand')    || '#EA1D2C', // Adaptado para iFood
    dark:     css('--text-1')   || '#111827',
    foggy:    css('--text-3')   || '#9CA3AF',
    bg:       css('--surface')  || '#FFFFFF',
    border:   css('--border')   || '#E5E7EB'
};
const GRID = 'rgba(0,0,0,0.05)';

function hexToRgba(hex, a) {
    const h = String(hex||'').replace('#','').trim();
    const full = (h.length===3) ? h.split('').map(c=>c+c).join('') : h;
    const n = parseInt(full||'000000', 16);
    return `rgba(${(n>>16)&255},${(n>>8)&255},${n&255},${a})`;
}

const defaultScales = (suggestMax=100) => ({
    x: { ticks:{color:THEME.foggy,font:{size:10}}, grid:{color:GRID} },
    y: {
        min:0, suggestedMax: suggestMax,
        ticks: {
            color:THEME.foggy, font:{size:10},
            callback: v => {
                if(v>=1000000) return 'R$ '+(v/1000000).toFixed(1)+'M';
                if(v>=1000)    return 'R$ '+(v/1000).toFixed(0)+'k';
                return 'R$ '+v.toFixed(0);
            }
        },
        grid:{color:GRID}
    }
});
const brlTip = ctx => ' ' + ctx.parsed.y.toLocaleString('pt-BR',{style:'currency',currency:'BRL'});

// ── Gráfico DONUT ──────────────────────────────────────────────────────────
(function(){
    const labels = window.FP_DATA_DASHBOARD.donutLabels;
    const values = window.FP_DATA_DASHBOARD.donutValues;
    if (!labels||labels.length===0) return;
    const ctx = document.getElementById('chartDonut');
    if (!ctx) return;
    
    // Paleta de cores dinâmica
    const colors = [THEME.brand, THEME.purple, THEME.orange, THEME.green, '#3B82F6', '#EC4899', '#14B8A6', '#F59E0B', '#8B5CF6', '#F43F5E', '#10B981', '#6366F1'];
    
    new Chart(ctx, {
        type:'doughnut',
        data: { labels, datasets:[{data:values, backgroundColor:colors.slice(0,labels.length), borderWidth:2, borderColor:THEME.bg, hoverOffset:8}] },
        options: {
            responsive:true, maintainAspectRatio:false,
            plugins:{
                legend:{position: window.innerWidth < 768 ? 'bottom' : 'right', labels:{font:{size:11},color:THEME.foggy,boxWidth:12,padding:8}},
                tooltip:{callbacks:{label:ctx=>{
                    const total=ctx.dataset.data.reduce((a,b)=>a+b,0);
                    const pct=total>0?(ctx.parsed/total*100).toFixed(1):'0.0';
                    const val=ctx.parsed.toLocaleString('pt-BR',{style:'currency',currency:'BRL'});
                    return ` ${val} (${pct}%)`;
                }}}
            },
            cutout:'65%',
            onClick: function(evt, elements) {
                if (!elements || elements.length === 0) return;
                const idx  = elements[0].index;
                const cat  = labels[idx];
                const mesV = window.FP_DATA_DASHBOARD.mes;
                _drillDownCategoria(cat, mesV);
            }
        }
    });
    document.getElementById('chartDonut').style.cursor = 'pointer';
})();

// ── Modal de Detalhes da Categoria (Drill-Down) Seguro ──────────────
async function _drillDownCategoria(catNome, mes) {
    const modal = document.getElementById('drilldownModal');
    if (!modal) return;
    
    document.getElementById('drilldownTitle').innerHTML = `<i class="bi bi-tags-fill me-2" style="color:var(--brand);"></i>${catNome} <span class="text-muted" style="font-size:0.8rem;">(${mes})</span>`;
    document.getElementById('drilldownBody').innerHTML = '<div class="text-center py-5"><div class="spinner-border" style="color:var(--brand);"></div><div class="mt-2 text-muted small">Extraindo dados do servidor...</div></div>';
    
    const drillLink = document.getElementById('drilldownLink');
    if (drillLink) drillLink.href = '/lancamentos?mes=' + encodeURIComponent(mes) + '&categoria_nome=' + encodeURIComponent(catNome);
    
    new bootstrap.Modal(modal).show();
    
    try {
        const url = '/lancamentos?mes=' + encodeURIComponent(mes) + '&cat_nome=' + encodeURIComponent(catNome);
        const resp = await fpFetchJSON(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        
        const data = await resp.json();
        const items = data.lancamentos || [];
        
        if (items.length === 0) {
            document.getElementById('drilldownBody').innerHTML = '<p class="text-muted text-center py-4">Sem registros alocados nesta categoria.</p>';
            return;
        }
        
        let html = '<div class="table-responsive"><table class="table table-sm table-hover align-middle mb-0">';
        html += '<thead><tr><th>Data Contábil</th><th>Especificação</th><th class="text-end">Valor Nominal</th></tr></thead><tbody>';
        let total = 0;
        
        const escH = s => String(s||'').replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
        const dataBR = s => { if(!s) return '—'; const p=String(s).slice(0,10).split('-'); return p.length===3?`${p[2]}/${p[1]}/${p[0]}`:s; };
        
        items.forEach(l => {
            const v = parseFloat(l.valor || 0);
            total += Math.abs(v);
            const vFmt = Math.abs(v).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
            const cor = v < 0 ? 'var(--despesa)' : 'var(--receita)';
            const descFull = escH(l.descricao) + (l.cliente_fornecedor ? ` <br><span class="text-muted" style="font-size:0.7rem;">${escH(l.cliente_fornecedor)}</span>` : '');
            
            html += `<tr>
                <td class="text-muted" style="font-size:0.8rem;white-space:nowrap;">${dataBR(l.data_competencia)}</td>
                <td style="font-size:0.85rem;line-height:1.2;color:var(--text-1);">${descFull}</td>
                <td class="text-end fw-bold" style="font-size:0.85rem;color:${cor};white-space:nowrap;">${vFmt}</td>
            </tr>`;
        });
        
        const totalFmt = total.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
        html += `</tbody><tfoot><tr><th colspan="2" class="text-uppercase text-muted" style="font-size:0.7rem;letter-spacing:1px;">Auditoria de ${items.length} registros</th>
            <th class="text-end fw-bold" style="color:var(--text-1);">${totalFmt}</th></tr></tfoot></table></div>`;
            
        document.getElementById('drilldownBody').innerHTML = html;
        
    } catch (e) {
        document.getElementById('drilldownBody').innerHTML = '<p class="text-danger text-center py-4"><i class="bi bi-exclamation-circle-fill me-2"></i>Falha ao contatar base de dados.</p>';
    }
}

// ── Gráfico TENDÊNCIA ─────────────────────────────────────────────────────
(function(){
    const ctx = document.getElementById('chartTendencia');
    if (!ctx) return;
    const labels = window.FP_DATA_DASHBOARD.trendLabels;
    const rec    = window.FP_DATA_DASHBOARD.trendRec;
    const desp   = window.FP_DATA_DASHBOARD.trendDesp;
    new Chart(ctx, {
        type:'line',
        data:{
            labels,
            datasets:[
                {label:'Entradas', data:rec,  borderColor:THEME.green, backgroundColor:hexToRgba(THEME.green,.15), tension:.4, fill:true, pointRadius:4, pointBackgroundColor:THEME.green, borderWidth:2},
                {label:'Saídas', data:desp, borderColor:THEME.red, backgroundColor:hexToRgba(THEME.red,.10), tension:.4, fill:true, pointRadius:4, pointBackgroundColor:THEME.red, borderWidth:2}
            ]
        },
        options:{
            responsive:true, maintainAspectRatio:false,
            interaction:{mode:'index',intersect:false},
            plugins:{legend:{position:'top', labels:{color:THEME.foggy,font:{size:11,weight:'bold'},boxWidth:12,usePointStyle:true}}, tooltip:{callbacks:{label:brlTip}}},
            scales: defaultScales()
        }
    });
})();

// ── Assistente "Cabe no bolso?" Ajax ──────────────────────────────────────
(function(){
  const form = document.getElementById("cnbForm");
  if (!form) return;
  const elValor = document.getElementById("cnbValor");
  const elParcelas = document.getElementById("cnbParcelas");
  const out = document.getElementById("cnbResult");
  const csrf = window.FP_DATA_DASHBOARD.csrf;

  form.addEventListener("submit", async (e)=>{
    e.preventDefault();
    const btn = form.querySelector('button');
    const valor = parseFloat((elValor.value||"0").replace(",", "."));
    const parcelas = parseInt(elParcelas.value||"1",10) || 1;
    
    if (!valor || valor <= 0){
      out.innerHTML = "<span class=\"text-warning fw-bold\"><i class=\"bi bi-exclamation-triangle-fill me-1\"></i>Valor inválido.</span>";
      return;
    }
    
    btn.disabled = true;
    out.innerHTML = "<div class=\"spinner-border spinner-border-sm text-success me-2\"></div><span class=\"text-muted\">A processar simulação via IA...</span>";
    
    try {
      const resp = await fpFetchJSON(window.FP_DATA_DASHBOARD.urlCabeNoBolso, {
        method: "POST",
        headers: {"Content-Type":"application/json", "X-CSRFToken": csrf},
        body: JSON.stringify({valor, parcelas, mes: window.FP_DATA_DASHBOARD.mes})
      });
      const data = await resp.json();
      
      if (!resp.ok){
        out.innerHTML = `<span class="text-danger fw-bold"><i class="bi bi-x-circle-fill me-1"></i>${data?.error || "Servidor IA ocupado."}</span>`;
        return;
      }
      
      const badge = data.ok ? `<span class="badge bg-success me-1 mb-1"><i class="bi bi-check-circle-fill me-1\"></i>Viável</span>` : `<span class="badge bg-danger me-1 mb-1"><i class="bi bi-exclamation-octagon-fill me-1\"></i>Alerta de Risco</span>`;
      const _purified_dash = (typeof DOMPurify !== "undefined") ? DOMPurify.sanitize(`${badge} <strong style="color:var(--text-1);">${data.titulo || ""}</strong><div class="mt-1" style="font-size:0.8rem;line-height:1.4;">${data.resumo || ""}</div>`) : `${badge} <strong style="color:var(--text-1);">${data.titulo || ""}</strong><div class="mt-1" style="font-size:0.8rem;line-height:1.4;">${data.resumo || ""}</div>`;
      out.innerHTML = _purified_dash;
      
    } catch(err){
      out.innerHTML = "<span class=\"text-danger fw-bold\"><i class=\"bi bi-x-circle-fill me-1\"></i>Falha de conexão à rede neural.</span>";
    } finally {
      btn.disabled = false;
    }
  });
})();

// ── FIX: Explicação ritmo de gastos ───────────────────────────────────────
function fpExplicarRitmoDastas(btn) {
  const msg = "📊 <strong>O que é isso?</strong><br><br>" +
    "É o <strong>ritmo de consumo</strong> do seu orçamento mensal.<br><br>" +
    "• <strong>Verde (≤ 75%)</strong>: Dentro do planejado ✅<br>" +
    "• <strong>Amarelo (75-100%)</strong>: Atenção, gastando rápido ⚠️<br>" +
    "• <strong>Vermelho (> 100%)</strong>: Orçamento estourado 🚨<br><br>" +
    "A <strong>cota diária</strong> indica quanto você pode gastar por dia para não ultrapassar o limite definido no orçamento mensal.";
  
  // Remove tooltip anterior se existir
  const existing = document.getElementById('burnRateTooltip');
  if (existing) { existing.remove(); return; }
  
  const tooltip = document.createElement('div');
  tooltip.id = 'burnRateTooltip';
  tooltip.style.cssText = 'position:fixed;top:50%;left:50%;transform:translate(-50%,-50%);background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:20px 24px;box-shadow:0 20px 40px rgba(0,0,0,.2);z-index:9999;max-width:340px;font-size:.875rem;line-height:1.6;';
  tooltip.innerHTML = msg + "<br><br><button type='button' onclick=\"document.getElementById('burnRateTooltip').remove()\" style='background:var(--brand);color:#fff;border:none;border-radius:8px;padding:6px 16px;cursor:pointer;font-weight:600;width:100%;'>Entendi ✓</button>";
  document.body.appendChild(tooltip);
  
  // Fechar ao clicar fora
  setTimeout(() => {
    document.addEventListener('click', function closeTooltip(e) {
      if (!tooltip.contains(e.target) && e.target !== btn) {
        tooltip.remove();
        document.removeEventListener('click', closeTooltip);
      }
    });
  }, 100);
}

// ── NOVO-SKELETON-001 (v50): Skeleton Loading para KPI cards ───────────────
(function() {
  // Gera skeletons antes da página ficar visível
  const kpiRow = document.getElementById('kpiRow');
  if (!kpiRow) return;

  // Marca os cards como "carregados" com fade-in suave
  const cards = kpiRow.querySelectorAll('.kpi-card');
  cards.forEach(function(card) {
    card.style.opacity = '0';
    card.style.transform = 'translateY(8px)';
    card.style.transition = 'opacity .4s ease, transform .4s ease';
  });

  // Revela os cards progressivamente quando o DOM está pronto
  requestAnimationFrame(function() {
    cards.forEach(function(card, i) {
      setTimeout(function() {
        card.style.opacity = '1';
        card.style.transform = 'translateY(0)';
      }, 60 * i);
    });
  });
})();

// ── NOVO-FLUXO-001 (v50): Gráfico de Saldo Projetado 30 dias ──────────────
(function() {
  var fluxo30Ctx = document.getElementById('chartFluxo30');
  if (!fluxo30Ctx) return;
  var rawData = window.FP_DATA_DASHBOARD.fluxo30dias;
  if (!rawData || rawData.length === 0) {
    fluxo30Ctx.closest('.card').style.display = 'none';
    return;
  }
  var labels   = rawData.map(function(d){ return d.label; });
  var saldos   = rawData.map(function(d){ return d.saldo; });
  var entradas = rawData.map(function(d){ return d.entradas; });
  var saidas   = rawData.map(function(d){ return d.saidas; });

  var brandColor = getComputedStyle(document.documentElement).getPropertyValue('--brand').trim() || '#EA1D2C';
  var recColor   = getComputedStyle(document.documentElement).getPropertyValue('--receita').trim() || '#22c55e';
  var despColor  = getComputedStyle(document.documentElement).getPropertyValue('--despesa').trim() || '#ef4444';

  new Chart(fluxo30Ctx, {
    type: 'line',
    data: {
      labels: labels,
      datasets: [
        {
          label: 'Saldo Projetado',
          data: saldos,
          borderColor: brandColor,
          backgroundColor: brandColor + '22',
          borderWidth: 2.5,
          fill: true,
          tension: 0.35,
          pointRadius: 4,
          pointHoverRadius: 6,
          yAxisID: 'y',
        },
        {
          label: 'Entradas',
          data: entradas,
          borderColor: recColor,
          backgroundColor: 'transparent',
          borderWidth: 1.5,
          borderDash: [4,3],
          tension: 0.3,
          pointRadius: 3,
          yAxisID: 'y',
        },
        {
          label: 'Saídas',
          data: saidas,
          borderColor: despColor,
          backgroundColor: 'transparent',
          borderWidth: 1.5,
          borderDash: [4,3],
          tension: 0.3,
          pointRadius: 3,
          yAxisID: 'y',
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: 'top', labels: { boxWidth: 12, font: { size: 11 } } },
        tooltip: {
          callbacks: {
            label: function(ctx) {
              var val = ctx.parsed.y;
              return ' ' + ctx.dataset.label + ': R$ ' + val.toLocaleString('pt-BR', {minimumFractionDigits:2});
            }
          }
        }
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: { size: 10 } } },
        y: {
          ticks: {
            callback: function(v){ return 'R$' + v.toLocaleString('pt-BR', {maximumFractionDigits:0}); },
            font: { size: 10 }
          }
        }
      }
    }
  });
})();


/* ── Insight IA: carregado assincronamente, cache de 1 hora no localStorage ── */
(function () {
  var MES = window.FP_DATA_DASHBOARD.mes;
  var CACHE_KEY = 'ia_insight_' + MES;
  var CACHE_TTL = 3600000; // 1 hora em ms
  var DISMISS_KEY = 'ia_insight_dismissed_' + MES;

  function renderInsight(data) {
    if (!data || !data.ok || !data.frase) return;
    try {
      if (localStorage.getItem(DISMISS_KEY) === '1') return;
    } catch(e) {}

    var block = document.getElementById('ia-insight-block');
    var icon  = document.getElementById('ia-insight-icon');
    var frase = document.getElementById('ia-insight-frase');
    var link  = document.getElementById('ia-insight-link');

    if (!block || !frase) return;

    frase.textContent = data.frase;
    if (icon && data.icone) {
      icon.className = 'bi ' + data.icone;
      icon.style.cssText = 'font-size:1.4rem;color:var(--brand);flex-shrink:0;';
    }
    if (link && data.link_url && data.link_texto) {
      link.href = data.link_url;
      link.textContent = data.link_texto;
      link.style.display = '';
    }
    block.style.display = '';
  }

  function fetchInsight() {
    fpFetchJSON('/api/ia/insight-dashboard', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.FP_DATA_DASHBOARD.csrf },
      credentials: 'same-origin'
    })
    .then(function(r) { return r.ok ? r.json() : null; })
    .then(function(data) {
      if (!data || !data.ok) return;
      try {
        localStorage.setItem(CACHE_KEY, JSON.stringify({ data: data, ts: Date.now() }));
      } catch(e) {}
      renderInsight(data);
    })
    .catch(function() {}); // falha silenciosa — bloco simplesmente não aparece
  }

  document.addEventListener('DOMContentLoaded', function () {
    // Só carrega para o mês atual
    var hoje = new Date();
    var mesAtual = hoje.getFullYear() + '-' + String(hoje.getMonth() + 1).padStart(2, '0');
    if (MES !== mesAtual) return;

    try {
      var cached = JSON.parse(localStorage.getItem(CACHE_KEY) || 'null');
      if (cached && cached.data && (Date.now() - cached.ts) < CACHE_TTL) {
        renderInsight(cached.data);
        return;
      }
    } catch(e) {}

    // Delay pequeno para não disputar recursos com o carregamento inicial
    setTimeout(fetchInsight, 800);
  });
})();


(function(){
                    var arc = document.getElementById('gaugeArc');
                    if(arc){
                        var target = parseFloat(arc.dataset.target || 251.2);
                        requestAnimationFrame(function(){
                            setTimeout(function(){ arc.style.strokeDashoffset = target; }, 120);
                        });
                    }
                })();
