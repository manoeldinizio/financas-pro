{% extends "base.html" %}
{% block title %}Patrimônio — FinançasPro {% endblock %}
{% block page_key %}patrimonio{% endblock %}

{% block content %}
<div class="py-3 py-lg-4">
<div class="d-flex flex-wrap justify-content-between align-items-center mb-4 gap-3">
  <div>
    <h1 class="section-title mb-1"><i class="bi bi-box-seam-fill me-2" style="color:var(--investido);"></i>O Seu Império</h1>
    <p class="section-subtitle mb-0">Monitorize ativos, dívidas e a distribuição do seu Património Líquido.</p>
  </div>
  
  <form method="POST" class="d-flex gap-2 align-items-center form-loading">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <input type="hidden" name="acao" value="snapshot">
    <div class="input-group shadow-sm" style="border-radius:var(--r-md);overflow:hidden;">
        <input type="month" class="form-control border-0 fw-bold" name="ano_mes" value="{{ (snaps[0]['ano_mes'] if snaps and snaps|length>0 else '') }}" style="max-width:160px;background:var(--surface);">
        <button class="btn fw-bold" style="background:var(--brand-lt);color:var(--brand);"><i class="bi bi-camera-fill me-2"></i>Tirar Foto</button>
    </div>
  </form>
</div>

<div class="row g-3 mb-4">
  <div class="col-12 col-md-3">
    <div class="kpi-card h-100 shadow-sm" style="border-top:4px solid var(--receita);background:var(--surface);">
      <div class="kpi-label text-muted"><i class="bi bi-graph-up-arrow text-success me-1"></i>TOTAL DE ATIVOS</div>
      <div class="kpi-value text-success mb-1">{{ resumo.ativos|brl }}</div>
      <div class="kpi-sub text-muted mt-2">Bens e investimentos a seu favor.</div>
    </div>
  </div>
  <div class="col-12 col-md-3">
    <div class="kpi-card h-100 shadow-sm" style="border-top:4px solid var(--despesa);background:var(--surface);">
      <div class="kpi-label text-muted"><i class="bi bi-graph-down-arrow text-danger me-1"></i>TOTAL DE PASSIVOS</div>
      <div class="kpi-value text-danger mb-1">{{ resumo.passivos|brl }}</div>
      <div class="kpi-sub text-muted mt-2">Dívidas e financiamentos.</div>
    </div>
  </div>
  <div class="col-12 col-md-3">
    <div class="kpi-card h-100 shadow-sm" style="border-top:4px solid var(--investido);background:var(--surface);">
      <div class="kpi-label text-muted"><i class="bi bi-gem text-primary me-1"></i>PATRIMÓNIO LÍQUIDO</div>
      <div class="kpi-value text-primary mb-1" style="font-size:1.8rem;">{{ resumo.liquido|brl }}</div>
      <div class="kpi-sub fw-bold mt-2">A sua Riqueza Real.</div>
    </div>
  </div>
  <div class="col-12 col-md-3">
    <div class="kpi-card h-100 shadow-sm" style="border-top:4px solid var(--purple);background:var(--surface);">
      <div class="kpi-label text-muted"><i class="bi bi-pie-chart-fill text-purple me-1"></i>ALOCAÇÃO VARIÁVEL</div>
      <div class="kpi-value mb-1" style="color:var(--purple);">{{ "%.0f"|format(resumo.pct_variavel) }}%</div>
      <div class="kpi-sub mt-2">
          Fixa: <span class="fw-bold text-dark">{{ resumo.fixa|brl }}</span><br>
          Var:  <span class="fw-bold text-dark">{{ resumo.variavel|brl }}</span>
      </div>
    </div>
  </div>
</div>

<div class="row g-4 mb-4">
    <div class="col-12 col-xl-4">
        <div class="card p-4 shadow-sm border-0 h-100" style="border-radius:var(--r-xl);">
          <h5 class="fw-bold text-dark mb-4"><i class="bi bi-plus-square-fill me-2 text-success"></i>Adicionar Bem / Dívida</h5>
          <form method="POST" class="row g-3 form-loading">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <input type="hidden" name="acao" value="add">

            <div class="col-12">
              <label class="form-label text-muted small fw-bold">Categoria Patrimonial</label>
              <select class="form-select form-select-lg fw-bold text-dark" name="tipo" id="tipoPat" onchange="ajustarCamposPat()">
                <option value="reserva">🛡️ Reserva de Emergência</option>
                <option value="investimento">📈 Investimento / Ação</option>
                <option value="bem">🏠 Bem Físico (Imóvel, Carro)</option>
                <option value="divida">📉 Dívida / Financiamento</option>
                <option value="projeto">🎯 Projeto / Meta Futura</option>
              </select>
            </div>

            <div class="col-12">
              <label class="form-label text-muted small fw-bold">Descrição</label>
              <input class="form-control" name="descricao" placeholder="Ex.: Tesouro Direto, Hipoteca..." required>
            </div>

            <div class="col-12" id="campoValor">
              <label class="form-label text-muted small fw-bold">Valor Atual (R$)</label>
              <input type="text" inputmode="numeric" class="form-control form-control-lg fw-black money-input text-success" name="valor" value="0">
            </div>

            <div class="col-12" id="campoAcumulado">
              <label class="form-label text-muted small fw-bold">Saldo Acumulado (R$)</label>
              <input type="text" inputmode="numeric" class="form-control money-input" name="acumulado" value="0">
            </div>

            <div class="col-12" id="campoSaldoDevedor" style="display:none;">
              <label class="form-label text-muted small fw-bold">Total a Pagar (R$)</label>
              <input type="text" inputmode="numeric" class="form-control form-control-lg fw-black money-input text-danger" name="saldo_devedor" value="0">
            </div>
            
            <div class="col-12 mt-2">
                <a class="text-decoration-none small fw-bold text-muted" data-bs-toggle="collapse" href="#advancedPatForm" role="button">
                    <i class="bi bi-chevron-down me-1"></i>Mostrar Configurações de Risco / Corretora
                </a>
            </div>
            
            <div class="collapse col-12" id="advancedPatForm">
                <div class="row g-3 p-3 rounded-3" style="background:var(--surface-2);border:1px dashed var(--border);">
                    <div class="col-12">
                      <label class="form-label text-muted small fw-bold">Instituição / Ticker</label>
                      <input class="form-control form-control-sm" name="instituicao" placeholder="Ex.: XP, Binance, PETR4...">
                    </div>
                    <div class="col-12" id="campoClasse">
                      <label class="form-label text-muted small fw-bold">Risco (Classe)</label>
                      <select class="form-select form-select-sm" name="classe_investimento">
                        <option value="">Indefinido</option>
                        <option value="Fixa">Renda Fixa (Seguro)</option>
                        <option value="Variável">Renda Variável (Risco)</option>
                      </select>
                    </div>
                    <div class="col-6" id="campoPrazo">
                      <label class="form-label text-muted small fw-bold">Horizonte</label>
                      <select class="form-select form-select-sm" name="prazo_projeto">
                        <option value="">N/A</option>
                        <option value="Reserva">Liquidez Diária</option>
                        <option value="Curto">Curto Prazo</option>
                        <option value="Médio">Médio Prazo</option>
                        <option value="Longo">Longo Prazo</option>
                        <option value="Aposen">Aposentadoria</option>
                      </select>
                    </div>
                    <div class="col-6" id="campoAnoAlvo">
                      <label class="form-label text-muted small fw-bold">Ano Alvo</label>
                      <input type="number" class="form-control form-control-sm" name="ano_alvo" min="1900" max="2100" placeholder="Ex: 2040">
                    </div>
                </div>
            </div>

            <div class="col-12 mt-4 pt-3 border-top">
              <button class="btn btn-brand btn-lg w-100 fw-bold shadow-sm"><i class="bi bi-save2-fill me-2"></i>Registrar Bem na Base</button>
            </div>
          </form>
        </div>
    </div>
    
    <div class="col-12 col-xl-8">
        <div class="card p-0 shadow-sm border-0 h-100" style="border-radius:var(--r-xl);overflow:hidden;">
          <div class="card-header p-4 bg-white border-bottom d-flex justify-content-between align-items-center">
            <h5 class="mb-0 fw-bold text-dark"><i class="bi bi-list-columns-reverse me-2 text-muted"></i>Inventário Global</h5>
            <span class="badge bg-light text-dark border shadow-sm">{{ itens|length }} Peças Patrimoniais</span>
          </div>

          <div class="table-responsive" style="height:calc(100% - 75px);overflow-y:auto;">
            <table class="table table-hover align-middle mb-0" style="min-width: 900px;">
              <thead style="background:var(--surface-2);position:sticky;top:0;z-index:2;">
                <tr>
                  <th class="ps-4 text-muted small fw-bold">DESCRIÇÃO</th>
                  <th class="text-muted small fw-bold">SETOR</th>
                  <th class="text-end text-muted small fw-bold">VALOR ATIVO</th>
                  <th class="text-end text-muted small fw-bold">PASSIVO</th>
                  <th class="text-muted small fw-bold text-center">TICKER / BOLSA</th>
                  <th class="text-end pe-4 text-muted small fw-bold">AÇÕES</th>
                </tr>
              </thead>
              <tbody>
                {% for p in itens %}
                <tr style="border-left: 3px solid {% if p['tipo'] == 'divida' %}var(--despesa){% else %}var(--receita){% endif %};">
                  <td class="ps-4">
                      <div class="fw-bold text-dark" style="font-size:0.95rem;">{{ p['descricao'] }}</div>
                      <div class="text-muted small">
                          <span class="badge bg-secondary me-1" style="font-size:0.6rem;">{{ p['tipo']|upper }}</span>
                          {% if p['prazo_projeto'] %}{{ p['prazo_projeto'] }}{% endif %}
                          {% if p['ano_alvo'] %} ({{ p['ano_alvo'] }}){% endif %}
                      </div>
                  </td>
                  <td>
                      <div class="fw-semibold text-dark" style="font-size:0.85rem;">{{ p['instituicao'] or '—' }}</div>
                      <div class="text-muted small">{{ p['classe_investimento'] or '—' }}</div>
                  </td>
                  <td class="text-end fw-bold {% if p['tipo'] != 'divida' %}text-success{% else %}text-muted{% endif %}">
                      {{ (p['valor'] or 0)|brl }}
                      {% if p['acumulado'] > 0 %}
                      <div class="text-muted small fw-normal">Acum: {{ p['acumulado']|brl }}</div>
                      {% endif %}
                  </td>
                  <td class="text-end fw-bold {% if p['tipo'] == 'divida' %}text-danger{% else %}text-muted{% endif %}">
                      {{ (p['saldo_devedor'] or 0)|brl }}
                  </td>
                  
                  <td class="text-center">
                    {% if p['classe_investimento'] in ['Variável', 'Fixa'] and p['instituicao'] %}
                      <span class="badge" style="background:var(--surface-3);color:var(--brand);border:1px solid var(--brand-border);letter-spacing:1px;">{{ p['instituicao'] }}</span>
                    {% else %}
                      <span class="text-muted small">—</span>
                    {% endif %}
                  </td>
                  
                  <td class="text-end pe-4">
                    {% if p['classe_investimento'] in ['Variável', 'Fixa'] %}
                      <button class="btn btn-sm btn-outline-warning btn-cotacao me-1" data-id="{{ p['id'] }}" data-ticker="{{ p['instituicao'] or '' }}" title="Forçar Atualização na Bolsa" style="border-radius:var(--r-sm);">
                        <i class="bi bi-graph-up-arrow"></i>
                      </button>
                    {% endif %}
                    <button class="btn btn-sm btn-outline-secondary me-1" type="button" data-bs-toggle="collapse" data-bs-target="#edit{{ p['id'] }}" style="border-radius:var(--r-sm);"><i class="bi bi-pencil-fill"></i></button>
                    
                    <form action="{{ url_for('patrimonio.deletar_patrimonio', id=p['id']) }}" method="POST" class="d-inline form-loading" onsubmit="return confirm('Confirma a exclusão deste item do balanço patrimonial?')">
                      <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                      <button class="btn btn-sm btn-outline-danger" style="border-radius:var(--r-sm);"><i class="bi bi-trash3-fill"></i></button>
                    </form>
                  </td>
                </tr>
                
                <tr class="collapse bg-light" id="edit{{ p['id'] }}">
                  <td colspan="6" class="p-4 border-bottom">
                    <form method="POST" class="row g-3">
                      <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                      <input type="hidden" name="acao" value="update">
                      <input type="hidden" name="id" value="{{ p['id'] }}">
                      
                      <div class="col-12 fw-bold text-brand small text-uppercase mb-2"><i class="bi bi-sliders me-2"></i>Ajuste Manual do Item</div>
                      
                      <div class="col-6 col-md-3">
                        <label class="form-label text-muted small fw-bold">Novo Valor</label>
                        <input type="text" inputmode="numeric" class="form-control money-input" name="valor" value="{{ p['valor'] or 0 }}">
                      </div>
                      <div class="col-6 col-md-3">
                        <label class="form-label text-muted small fw-bold">Novo Acumulado</label>
                        <input type="text" inputmode="numeric" class="form-control money-input" name="acumulado" value="{{ p['acumulado'] or 0 }}">
                      </div>
                      <div class="col-6 col-md-3">
                        <label class="form-label text-muted small fw-bold">Dívida Restante</label>
                        <input type="text" inputmode="numeric" class="form-control money-input text-danger" name="saldo_devedor" value="{{ p['saldo_devedor'] or 0 }}">
                      </div>
                      <div class="col-6 col-md-3">
                        <label class="form-label text-muted small fw-bold">Classe Risco</label>
                        <select class="form-select" name="classe_investimento">
                          <option value="" {% if not p['classe_investimento'] %}selected{% endif %}>N/A</option>
                          <option value="Fixa" {% if p['classe_investimento']=='Fixa' %}selected{% endif %}>Renda Fixa</option>
                          <option value="Variável" {% if p['classe_investimento']=='Variável' %}selected{% endif %}>Renda Variável</option>
                        </select>
                      </div>
                      <div class="col-12 text-end mt-3 border-top pt-3">
                        <button class="btn btn-brand fw-bold px-4 rounded-pill shadow-sm"><i class="bi bi-check2-circle me-2"></i>Salvar Modificações</button>
                      </div>
                    </form>
                  </td>
                </tr>
                {% else %}
                <tr><td colspan="6" class="text-center text-muted py-5"><i class="bi bi-safe fs-1 d-block mb-3 opacity-25"></i>Ainda não há bens cadastrados. Construa o seu império ao lado.</td></tr>
                {% endfor %}
              </tbody>
            </table>
          </div>
        </div>
    </div>
</div>

<div class="row g-4 mb-5">
    <div class="col-12 col-lg-6">
        <div class="card p-4 shadow-sm border-0 h-100" style="border-radius:var(--r-xl);">
          <h6 class="fw-bold mb-4 text-dark"><i class="bi bi-bar-chart-line-fill text-brand me-2"></i>Distribuição Estratégica</h6>
          <div class="chart-container" style="height:250px;">
            <canvas id="chartAlocacaoPat"></canvas>
          </div>
        </div>
    </div>
    
    <div class="col-12 col-lg-6">
        <div class="card p-4 shadow-sm border-0 h-100" style="border-radius:var(--r-xl);">
          <div class="d-flex justify-content-between align-items-center mb-4">
            <h6 class="mb-0 fw-bold text-dark"><i class="bi bi-camera-fill me-2" style="color:var(--purple);"></i>Linha do Tempo (Snapshots)</h6>
            <span class="badge bg-light text-muted border shadow-sm">Últimos 12</span>
          </div>

          <div class="table-responsive bg-white rounded-3 border">
            <table class="table table-hover align-middle mb-0">
              <thead style="background:var(--surface-2);">
                  <tr>
                      <th class="ps-3 py-3 text-muted small fw-bold">MÊS</th>
                      <th class="text-end py-3 text-muted small fw-bold">P. LÍQUIDO</th>
                      <th class="text-end pe-3 py-3 text-muted small fw-bold">RISCO</th>
                  </tr>
              </thead>
              <tbody>
                {% for s in snaps %}
                <tr>
                  <td class="ps-3 fw-bold text-dark"><i class="bi bi-calendar-event me-2 text-muted"></i>{{ s['ano_mes'] }}</td>
                  <td class="text-end fw-black text-success">{{ s['patrimonio_liquido']|brl }}</td>
                  <td class="text-end pe-3">
                      <span class="badge rounded-pill" style="background:var(--purple-bg);color:var(--purple);">{{ "%.0f"|format(s['pct_variavel']) }}% Var</span>
                  </td>
                </tr>
                {% else %}
                <tr><td colspan="3" class="text-center text-muted py-4">Clique em "Tirar Foto" no topo para arquivar o seu primeiro momento patrimonial.</td></tr>
                {% endfor %}
              </tbody>
            </table>
          </div>
        </div>
    </div>
</div>

</div>
{% endblock %}

{% block scripts %}
<script>
// Atualização de cotação via API com Loader Elegante
(function () {
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || document.querySelector('input[name="csrf_token"]')?.value || '';

  document.querySelectorAll('.btn-cotacao').forEach(btn => {
    btn.addEventListener('click', async function () {
      const id = this.dataset.id;
      let ticker = (this.dataset.ticker || '').trim().toUpperCase();

      if (!ticker) {
        ticker = prompt('O sistema precisa de saber a sigla na bolsa (Ticker). Ex: PETR4, AAPL, BTC:', '');
        if (!ticker) return;
        ticker = ticker.trim().toUpperCase();
      }

      const quantidade = parseFloat(prompt(`Bolsa: ${ticker}\nQuantas ações/frações detém desta sigla?\n(Deixe 0 para usar apenas o preço unitário)`, '0') || '0');
      if (isNaN(quantidade)) return;

      this.disabled = true;
      this.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';

      try {
        const resp = await fetch(`/api/patrimonio/${id}/atualizar_cotacao`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
          body: JSON.stringify({ ticker, quantidade }),
        });
        const data = await resp.json();
        
        if (data.ok) {
          showToast(`Bolsa: ${ticker} a R$ ${data.preco?.toFixed(2)}. Saldo atualizado com sucesso!`, 'success');
          setTimeout(() => location.reload(), 2000);
        } else {
          showToast('Corretora/API rejeitou: ' + (data.error || 'Ticker não encontrado.'), 'danger');
        }
      } catch (e) {
        showToast('Sem ligação à Bolsa.', 'danger');
      } finally {
        this.disabled = false;
        this.innerHTML = '<i class="bi bi-graph-up-arrow"></i>';
      }
    });
  });
})();

// Oculta campos desnecessários baseado na Categoria
function ajustarCamposPat(){
  const tipo = document.getElementById('tipoPat').value;
  const classe = document.getElementById('campoClasse');
  const valor = document.getElementById('campoValor');
  const acum = document.getElementById('campoAcumulado');
  const saldo = document.getElementById('campoSaldoDevedor');
  const prazo = document.getElementById('campoPrazo');
  const anoAlvo = document.getElementById('campoAnoAlvo');

  classe.style.display = (tipo === 'investimento') ? 'block' : 'none';
  saldo.style.display  = (tipo === 'divida') ? 'block' : 'none';

  if(prazo) prazo.style.display = (tipo === 'investimento' || tipo === 'projeto' || tipo === 'reserva') ? 'block' : 'none';
  if(anoAlvo) anoAlvo.style.display = (tipo === 'investimento' || tipo === 'projeto') ? 'block' : 'none';

  valor.style.display  = (tipo === 'divida') ? 'none' : 'block';
  acum.style.display = (tipo === 'reserva' || tipo === 'projeto') ? 'block' : 'none';
}
ajustarCamposPat();

// Gráfico de alocação por tipo de patrimônio com Cores Dinâmicas do Tema
(function(){
  const ctx = document.getElementById('chartAlocacaoPat');
  if(!ctx) return;
  const itens = {{ itens|tojson }};
  const tipos = {};
  
  itens.forEach(it => {
    if(it.tipo && it.tipo !== 'divida' && it.tipo !== 'projeto') {
      const labelFormatado = it.tipo.charAt(0).toUpperCase() + it.tipo.slice(1);
      tipos[labelFormatado] = (tipos[labelFormatado]||0) + (it.valor||0);
    }
  });
  
  const labels = Object.keys(tipos);
  const values = Object.values(tipos);
  if(labels.length === 0) return;
  
  const rootStyle = getComputedStyle(document.documentElement);
  const colors = [
      rootStyle.getPropertyValue('--investido').trim() || '#2563eb', 
      rootStyle.getPropertyValue('--receita').trim() || '#16a34a', 
      rootStyle.getPropertyValue('--brand').trim() || '#FF385C', 
      rootStyle.getPropertyValue('--purple').trim() || '#7c3aed', 
      '#d97706', '#0ea5e9'
  ];
  
  new Chart(ctx, {
    type: 'bar',
    data: {
      labels: labels,
      datasets: [{ label: 'Valor Líquido', data: values, backgroundColor: colors.slice(0, labels.length), borderRadius: 8 }]
    },
    options: {
      indexAxis: 'y',
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: ctx => ` ${ctx.parsed.x.toLocaleString('pt-BR',{style:'currency',currency:'BRL'})}` } }
      },
      scales: {
        x: { ticks: { color: rootStyle.getPropertyValue('--text-3').trim() || '#9CA3AF', font:{size:10}, callback: v => 'R$ '+(v/1000).toFixed(0)+'k' }, grid: { color: 'rgba(0,0,0,0.05)' } },
        y: { ticks: { color: rootStyle.getPropertyValue('--text-1').trim() || '#111827', font:{size:11, weight:'bold'} }, grid: { display:false } }
      }
    }
  });
})();
</script>
{% endblock %}