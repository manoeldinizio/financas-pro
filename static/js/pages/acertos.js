/* Extraído de templates/acertos.html */

function atualizarSplit() {
    const tipo = document.querySelector('input[name="tipo_split"]:checked')?.value;
    
    // UI Botões Radio Styling
    document.querySelectorAll('input[name="tipo_split"]').forEach(r => {
        const lbl = document.querySelector(`label[for="${r.id}"]`);
        if(r.checked) {
            lbl.classList.remove('btn-outline-secondary');
            lbl.classList.add('btn-dark');
            lbl.style.background = 'var(--text-1)';
            lbl.style.color = '#fff';
        } else {
            lbl.classList.add('btn-outline-secondary');
            lbl.classList.remove('btn-dark');
            lbl.style.background = '';
            lbl.style.color = '';
        }
    });
    
    // Mostra/Oculta campos
    document.querySelectorAll('.pct-field').forEach(el => {
        el.style.display = tipo === 'percentual' ? '' : 'none';
        const span = el.closest('.input-group').querySelector('span');
        if(span) span.style.display = tipo === 'percentual' ? '' : 'none';
    });
    document.querySelectorAll('.val-field').forEach(el => {
        el.style.display = tipo === 'personalizado' ? '' : 'none';
        const span = el.closest('.input-group').querySelector('span');
        if(span) span.style.display = tipo === 'personalizado' ? '' : 'none';
    });
    
    // Auto-calcula partes iguais no % para ajudar
    if(tipo === 'percentual') {
        const checks = document.querySelectorAll('.membro-check:checked');
        const n = checks.length;
        checks.forEach((c) => {
            const pct = document.querySelector(`input[name="pct_${c.value}"]`);
            if(pct) pct.value = n > 0 ? (100/n).toFixed(1) : 0;
        });
    }
}
atualizarSplit();

// Re-calcula % quando marca/desmarca membro
document.querySelectorAll('.membro-check').forEach(cb => {
    cb.addEventListener('change', () => {
        if(document.querySelector('input[name="tipo_split"]:checked')?.value === 'percentual') {
            atualizarSplit();
        }
    });
});

// Datas padrão
document.addEventListener('DOMContentLoaded', () => {
    const dataFields = document.querySelectorAll('input[type="date"]');
    dataFields.forEach(f => {
        if(!f.value) f.value = localDateStr();
    });
});
