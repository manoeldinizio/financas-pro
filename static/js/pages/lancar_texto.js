/* Extraído de templates/lancar_texto.html */

// PATCH: Usar getCsrfToken() global (definida em includes/scripts/base.html)
// Evita SyntaxError 'Identifier csrfToken has already been declared' quando SW cacheia script duplicado
const _ltCsrf = () => (typeof getCsrfToken === 'function') ? getCsrfToken() : (document.querySelector('meta[name="csrf-token"]')?.content || '');
const subcategoriasMap = window.subcategoriasMap || {};
let dadosExtraidos = {};

function preencherExemplo(texto) {
    const i = document.getElementById('inputTexto');
    i.value = texto.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF] /g, '');
    i.focus();
}

function formatarBRL(valor) {
    const v = parseFloat(valor) || 0;
    const abs = Math.abs(v);
    const s = abs.toFixed(2).replace('.', ',').replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    return (v < 0 ? '- ' : '+ ') + 'R$ ' + s;
}

function escHTML(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function trilhaCategoria(cat, sub) {
    return cat ? (sub ? `${cat} › ${sub}` : cat) : '';
}

async function carregarSubcategorias(catId, selectedId = '') {
    const selectEl = document.getElementById('confSub');
    if (!selectEl) return;
    selectEl.innerHTML = '<option value="">Sem subcategoria</option>';
    if (!catId) return;

    let itens = Array.isArray(subcategoriasMap[String(catId)]) ? subcategoriasMap[String(catId)] : null;
    if (!itens) {
        try {
            const resp = await fetch(`/api/subcategorias/${catId}`);
            itens = await resp.json();
        } catch (e) {
            itens = [];
        }
    }
    (itens || []).forEach((sub) => {
        const opt = document.createElement('option');
        opt.value = sub.id;
        opt.textContent = sub.nome;
        if (String(sub.id) === String(selectedId || '')) opt.selected = true;
        selectEl.appendChild(opt);
    });
}

function adicionarMensagem(tipo, conteudo, html = false) {
    const area = document.getElementById('chatArea');
    const isUser = tipo === 'usuario';
    const div = document.createElement('div');
    div.className = 'd-flex gap-3 mb-4' + (isUser ? ' flex-row-reverse' : '');

    const avatar = document.createElement('div');
    avatar.className = 'rounded-circle shadow-sm flex-shrink-0 d-flex align-items-center justify-content-center';
    avatar.style.cssText = `width:36px;height:36px;background:${isUser ? 'var(--text-1)' : 'var(--brand-lt)'};color:${isUser ? 'white' : 'var(--brand)'};font-size:1.1rem;`;
    avatar.innerHTML = isUser ? '<i class="bi bi-person-fill"></i>' : '<i class="bi bi-robot"></i>';

    const bubble = document.createElement('div');
    bubble.className = 'p-3 rounded-4 shadow-sm';
    const borderR = isUser ? 'border-top-right-radius:4px;' : 'border-top-left-radius:4px;';
    bubble.style.cssText = `background:${isUser ? 'var(--text-1)' : 'var(--surface)'};color:${isUser ? 'white' : 'var(--text-1)'};max-width:85%;border:${isUser ? 'none' : '1px solid var(--border)'};${borderR}line-height:1.5;`;

    if (html) bubble.innerHTML = conteudo; else bubble.textContent = conteudo;

    div.appendChild(avatar);
    div.appendChild(bubble);
    area.appendChild(div);
    area.scrollTop = area.scrollHeight;
}

async function analisarTexto() {
    const input = document.getElementById('inputTexto');
    const texto = input.value.trim();
    if (!texto) return;

    adicionarMensagem('usuario', texto);
    input.value = '';
    document.getElementById('btnAnalisar').disabled = true;

    adicionarMensagem('bot', '<div class="d-flex align-items-center gap-2"><div class="spinner-border spinner-border-sm" style="color:var(--brand);"></div> <span class="fw-bold" style="color:var(--brand);">A IA está analisando a mensagem...</span></div>', true);

    try {
        const resp = await fetch('/api/lancar-texto/analisar', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': _ltCsrf() },
            body: JSON.stringify({ texto }),
        });

        document.getElementById('chatArea').lastChild?.remove();

        const data = await resp.json();
        if (data.erro) {
            adicionarMensagem('bot', `❌ <strong class="text-danger">Alerta do Sistema:</strong> ${escHTML(data.erro)}`, true);
            return;
        }

        dadosExtraidos = data;
        const isReceita = (data.valor > 0);
        const cor = isReceita ? 'var(--receita)' : 'var(--despesa)';
        const trilha = trilhaCategoria(data.cat_nome, data.sub_nome);
        const metaSugestao = data.fonte_categoria
            ? `<span class="badge bg-white text-dark border"><i class="bi bi-cpu-fill me-1"></i>${escHTML(data.fonte_categoria)}${data.auto_aprovavel ? ' · alta confiança' : ''}</span>`
            : '';

        const html = `
            <div class="mb-3 fw-bold"><i class="bi bi-lightning-charge-fill me-1 text-warning"></i>Extração concluída com sucesso.</div>
            <div style="background:var(--surface-2);border-radius:12px;padding:16px;border:1px solid var(--border);">
                <div class="d-flex justify-content-between align-items-center mb-3">
                    <span class="fw-bold fs-6">${escHTML(data.descricao)}</span>
                    <span class="fw-black fs-5" style="color:${cor};">${formatarBRL(data.valor_reais)}</span>
                </div>
                <div class="d-flex flex-wrap gap-2 mb-3">
                    <span class="badge bg-white text-dark border"><i class="bi bi-calendar-event me-1"></i>${escHTML(data.data)}</span>
                    ${trilha ? `<span class="badge" style="background:var(--brand-lt);color:var(--brand);"><i class="bi bi-tag-fill me-1"></i>${escHTML(trilha)}</span>` : ''}
                    <span class="badge bg-white text-dark border"><i class="bi bi-wallet2 me-1"></i>${escHTML(data.meio_nome)}</span>
                    ${data.parcelas > 1 ? `<span class="badge bg-white text-dark border"><i class="bi bi-collection me-1"></i>${data.parcelas}x</span>` : ''}
                    ${data.periodicidade_recorrencia ? `<span class="badge" style="background:var(--info-bg);color:var(--info);"><i class="bi bi-arrow-repeat me-1"></i>${escHTML(data.periodicidade_recorrencia)}</span>` : ''}
                    ${data.debito_automatico ? `<span class="badge" style="background:#e0f0ff;color:#1a6fc4;"><i class="bi bi-bank me-1"></i>Débito automático</span>` : ''}
                    ${metaSugestao}
                </div>
                <div class="d-flex align-items-center gap-2">
                    <small class="text-muted fw-bold" style="font-size:0.65rem;letter-spacing:1px;">ÍNDICE DE CONFIANÇA:</small>
                    <div class="progress flex-fill" style="height:6px;border-radius:99px;">
                        <div class="progress-bar ${data.confianca >= 80 ? 'bg-success' : data.confianca >= 50 ? 'bg-warning' : 'bg-danger'}" style="width:${data.confianca}%"></div>
                    </div>
                </div>
            </div>
            <div class="mt-3 d-flex gap-2">
                <button class="btn btn-success fw-bold px-4 flex-fill shadow-sm" onclick="abrirConfirmacao()"><i class="bi bi-check2-circle me-1"></i>Avançar e Validar</button>
                <button class="btn btn-outline-danger fw-bold flex-fill" onclick="this.closest('.d-flex.mb-4').remove()"><i class="bi bi-x-lg"></i></button>
            </div>`;
        adicionarMensagem('bot', html, true);

        document.getElementById('confDesc').value = data.descricao || '';
        document.getElementById('confData').value = data.data || '';
        document.getElementById('confValor').value = (Math.abs(data.valor || 0) / 100).toFixed(2).replace('.', ',');
        document.getElementById('confCat').value = data.id_categoria || '';
        await carregarSubcategorias(data.id_categoria || '', data.id_subcategoria || '');
        document.getElementById('confMeio').value = data.meio_pagamento || 'dinheiro';
        document.getElementById('confParcelas').value = data.parcelas || 1;
        document.getElementById('confPeriodicidade').value = data.periodicidade_recorrencia || '';
        document.getElementById('confDebitoAutomatico').checked = !!data.debito_automatico;
        document.getElementById('confSugestaoIa').textContent = trilha
            ? `Sugestão reaproveitada: ${trilha}${data.fonte_categoria ? ' · ' + data.fonte_categoria : ''}${data.auto_aprovavel ? ' · alta confiança' : ''}`
            : 'A IA pode sugerir categoria e subcategoria com base no seu histórico.';
    } catch (e) {
        document.getElementById('chatArea').lastChild?.remove();
        adicionarMensagem('bot', '❌ <strong class="text-danger">Timeout.</strong> Servidores neurais indisponíveis no momento.', true);
    } finally {
        document.getElementById('btnAnalisar').disabled = false;
        document.getElementById('inputTexto').focus();
    }
}

function abrirConfirmacao() {
    document.getElementById('previewDesc').textContent = dadosExtraidos.descricao || '—';
    const isReceita = (dadosExtraidos.valor > 0);
    const valorR = (dadosExtraidos.valor_reais || 0);
    const valorEl = document.getElementById('previewValor');

    valorEl.textContent = formatarBRL(valorR);
    valorEl.style.color = isReceita ? 'var(--receita)' : 'var(--despesa)';
    document.getElementById('previewData').textContent = dadosExtraidos.data || '—';
    document.getElementById('previewCat').innerHTML = dadosExtraidos.cat_nome
        ? `<i class="bi bi-tag-fill me-1"></i>${escHTML(trilhaCategoria(dadosExtraidos.cat_nome, dadosExtraidos.sub_nome))}`
        : '<i class="bi bi-slash-circle me-1"></i>Livre';
    document.getElementById('previewMeio').innerHTML = `<i class="bi bi-wallet2 me-1"></i>${escHTML(dadosExtraidos.meio_nome || '—')}`;
    document.getElementById('previewFonte').innerHTML = dadosExtraidos.fonte_categoria
        ? `<i class="bi bi-cpu-fill me-1"></i>${escHTML(dadosExtraidos.fonte_categoria)}${dadosExtraidos.auto_aprovavel ? ' · alta confiança' : ''}`
        : '<i class="bi bi-lightbulb me-1"></i>Sem sugestão';

    document.getElementById('confCat').value = dadosExtraidos.id_categoria || '';
    carregarSubcategorias(dadosExtraidos.id_categoria || '', dadosExtraidos.id_subcategoria || '');
    document.getElementById('confMeio').value = dadosExtraidos.meio_pagamento || 'dinheiro';
    document.getElementById('confParcelas').value = dadosExtraidos.parcelas || 1;
    document.getElementById('confPeriodicidade').value = dadosExtraidos.periodicidade_recorrencia || '';
    document.getElementById('confDebitoAutomatico').checked = !!dadosExtraidos.debito_automatico;

    const conf = dadosExtraidos.confianca || 0;
    document.getElementById('previewConfianca').textContent = `${conf}%`;
    const bar = document.getElementById('previewConfiancaBar');
    bar.style.width = `${conf}%`;
    bar.className = `progress-bar ${conf >= 80 ? 'bg-success' : conf >= 50 ? 'bg-warning' : 'bg-danger'}`;

    new bootstrap.Modal(document.getElementById('modalConfirmar')).show();
}

document.getElementById('btnSalvar').addEventListener('click', async () => {
    const desc = document.getElementById('confDesc').value.trim();
    const dataVal = document.getElementById('confData').value;
    const catSel = document.getElementById('confCat');
    const catId = catSel.value || null;
    const subId = document.getElementById('confSub').value || null;
    const meio = document.getElementById('confMeio').value;
    const parcelas = parseInt(document.getElementById('confParcelas').value || '1', 10) || 1;
    const periodicidade = document.getElementById('confPeriodicidade').value || '';
    const debitoAutomatico = document.getElementById('confDebitoAutomatico').checked;
    const valorStr = document.getElementById('confValor').value.replace(',', '.').replace(/[^\d.]/g, '');
    const valorFloat = parseFloat(valorStr) || 0;

    let ehReceita = false;
    if (catId) {
        const opt = catSel.options[catSel.selectedIndex];
        ehReceita = (opt.dataset.tipo === 'Receita');
    } else {
        ehReceita = (dadosExtraidos.valor > 0);
    }

    const valorCentavos = Math.round(valorFloat * 100) * (ehReceita ? 1 : -1);
    if (!desc) { showToast('Descrição é obrigatória.', 'warning'); return; }
    if (valorCentavos === 0) { showToast('Valor incorreto. O montante não pode ser zerado.', 'warning'); return; }

    const btn = document.getElementById('btnSalvar');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Salvando registro...';

    try {
        const resp = await fetch('/api/lancar-texto/salvar', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': _ltCsrf() },
            body: JSON.stringify({
                descricao: desc,
                valor: valorCentavos,
                data: dataVal,
                id_categoria: catId,
                id_subcategoria: subId,
                meio_pagamento: meio,
                parcelas: parcelas,
                periodicidade_recorrencia: periodicidade,
                debito_automatico: debitoAutomatico,
                ai_feedback: dadosExtraidos.ai_feedback || null,
            }),
        });
        const data = await resp.json();
        bootstrap.Modal.getInstance(document.getElementById('modalConfirmar')).hide();

        if (data.ok) {
            adicionarMensagem('bot', `<div class="d-flex align-items-center gap-2"><i class="bi bi-check-circle-fill text-success fs-5"></i> <strong>Transação validada!</strong> ${escHTML(data.mensagem || 'O registro consta no seu extrato atualizado.')}</div>`, true);
            setTimeout(() => location.reload(), 1500);
        } else {
            adicionarMensagem('bot', `❌ A transação foi recusada pelo sistema: ${escHTML(data.erro)}`, true);
        }
    } catch (e) {
        adicionarMensagem('bot', '❌ Falha crítica de conexão. O servidor ignorou a chamada.', true);
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-check2-circle me-2"></i>Confirmar e Salvar';
    }
});

document.getElementById('confCat')?.addEventListener('change', (e) => {
    const catId = e.target.value || '';
    document.getElementById('confSugestaoIa').textContent = catId
        ? 'Escolha uma subcategoria compatível ou mantenha em branco.'
        : 'A IA pode sugerir categoria e subcategoria com base no seu histórico.';
    carregarSubcategorias(catId, '');
});

document.getElementById('inputTexto').addEventListener('keypress', (e) => { if (e.key === 'Enter') analisarTexto(); });
if ((document.getElementById('inputTexto')?.value || '').trim()) { setTimeout(() => analisarTexto(), 300); }
document.getElementById('btnAnalisar').addEventListener('click', analisarTexto);
