/* Extraído de templates/notificacoes.html */

const _csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

async function marcarLida(id, el) {
  el.style.borderLeftColor = 'transparent';
  el.style.background = 'var(--surface)';
  const badge = el.querySelector('.notif-badge-indicator');
  if (badge) badge.remove();

  try {
      await fpFetchJSON('/api/notificacoes/marcar-lida', {
        method:'POST', 
        headers:{'Content-Type':'application/json','X-CSRFToken':_csrf},
        body: JSON.stringify({id})
      });
  } catch(e) {}
}

document.getElementById('btn-marcar-todas')?.addEventListener('click', async (e) => {
  const btn = e.target;
  btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
  try {
      await fpFetchJSON('/api/notificacoes/marcar-lida', {
          method:'POST', 
          headers:{'Content-Type':'application/json','X-CSRFToken':_csrf}, 
          body:'{}'
      });
      location.reload();
  } catch(e) { location.reload(); }
});

document.getElementById('btn-limpar')?.addEventListener('click', async (e) => {
  const btn = e.target;
  btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
  try {
      await fpFetchJSON('/api/notificacoes/limpar', {
          method:'POST', 
          headers:{'Content-Type':'application/json','X-CSRFToken':_csrf}
      });
      location.reload();
  } catch(e) { location.reload(); }
});
