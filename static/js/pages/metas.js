/* Extraído de templates/metas.html */

document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('input[type="date"]').forEach(inp => {
    if (!inp.value && !inp.classList.contains('no-auto-date')) {
        inp.value = localDateStr();
    }
  });
});

function abrirAporteAuto(metaId) {
  document.getElementById('aa-meta-id').value = metaId;
  new bootstrap.Modal(document.getElementById('modalAporteAuto')).show();
}

function toggleAporteAuto() {
  const tipo = document.getElementById('aa-tipo').value;
  document.getElementById('aa-valor-div').classList.toggle('d-none', tipo !== 'fixo');
  document.getElementById('aa-pct-div').classList.toggle('d-none', tipo !== 'percentual');
}

const formAuto = document.getElementById('form-aporte-auto');
if(formAuto) {
    formAuto.addEventListener('submit', async function(e) {
      e.preventDefault();
      const fd = new FormData(this);
      try {
          const r = await fpFetchJSON('/api/metas/aporte-auto', {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': document.querySelector('meta[name="csrf-token"]')?.content || ''},
            body: JSON.stringify(Object.fromEntries(fd))
          });
          const d = await r.json();
          if (d.ok) { 
              bootstrap.Modal.getInstance(document.getElementById('modalAporteAuto')).hide(); 
              showToast('Integração de aporte ativada!', 'success');
          } else {
              showToast(d.erro || 'Falha ao salvar configuração algorítmica.', 'danger');
          }
      } catch(err) {
          showToast('Erro de comunicação com o servidor financeiro.', 'danger');
      }
    });
}
