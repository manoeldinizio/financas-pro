/* Extraído de templates/envelopes.html */

function selecionarCor(el, cor) {
    document.querySelectorAll('.cor-radio').forEach(r => {
        const span = r.closest('label').querySelector('span');
        span.style.border = '3px solid transparent';
        span.style.transform = 'scale(1)';
    });
    el.style.border = '3px solid var(--text-1)';
    el.style.transform = 'scale(1.15)';
    document.getElementById('corSelecionada').value = cor;
}

document.addEventListener('DOMContentLoaded', () => {
    const primeiraCorSpan = document.querySelector('.cor-radio')?.closest('label').querySelector('span');
    if(primeiraCorSpan) {
        primeiraCorSpan.style.border = '3px solid var(--text-1)';
        primeiraCorSpan.style.transform = 'scale(1.15)';
    }

    const dataField = document.getElementById('alocarData');
    if(dataField && !dataField.value) dataField.value = localDateStr();
});

function abrirEdicao(id, nome, desc, meta, cor, icone) {
    document.getElementById('formEditarEnvelope').action = `/envelopes/editar/${id}`;
    document.getElementById('editNome').value = nome;
    document.getElementById('editDescricao').value = desc;
    document.getElementById('editMeta').value = meta.toFixed(2).replace('.', ',');
    document.getElementById('editCor').value = cor;
    
    const sel = document.getElementById('editIcone');
    if(sel) {
        for(let i=0; i<sel.options.length; i++) {
            if(sel.options[i].value === icone) { sel.selectedIndex = i; break; }
        }
    }
    new bootstrap.Modal(document.getElementById('modalEditarEnvelope')).show();
}

function vincularLancamento(lid, desc, valor, data, sugestaoEnvId = null) {
    document.getElementById('alocarEnvelopeId').value = sugestaoEnvId || '';
    document.getElementById('alocarDesc').value = desc;
    document.getElementById('alocarValor').value = Math.abs(valor).toFixed(2).replace('.', ',');
    document.getElementById('alocarData').value = data;
    
    const sel = document.getElementById('select_lancamento_vincular');
    if(sel) {
        for(let i=0; i<sel.options.length; i++) {
            if(sel.options[i].value === String(lid)) { sel.selectedIndex = i; break; }
        }
    }
    new bootstrap.Modal(document.getElementById('modalAlocar')).show();
}
