/* Extraído de templates/regras.html */

async function carregarSubRegra(){
  const cid = document.getElementById('reg_cat').value;
  const sub = document.getElementById('reg_sub');
  sub.disabled = true;
  sub.innerHTML = '<option value="">(Opcional)</option>';
  if(!cid) return;

  try{
    const r = await fetch(`/api/subcategorias/${cid}`);
    const arr = await r.json();
    sub.innerHTML = '<option value="">(Opcional)</option>';
    const _esc = s => String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
    (arr||[]).forEach(s => {
      sub.innerHTML += `<option value="${s.id}">${_esc(s.nome)}</option>`;
    });
    sub.disabled = false;
  }catch(e){}
}

// ================================================================
// DRAG-AND-DROP VISUAL HD — Reordenar prioridade das regras
// ================================================================
(function() {
  const tbody = document.getElementById('regrasTableBody');
  if (!tbody) return;

  let dragSrc = null;

  function onDragStart(e) {
    dragSrc = this;
    this.style.opacity = '0.3';
    this.style.background = 'var(--brand-lt)';
    e.dataTransfer.effectAllowed = 'move';
  }
  function onDragOver(e) {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    this.style.borderTop = '2px dashed var(--brand)';
    return false;
  }
  function onDragLeave() {
    this.style.borderTop = '';
  }
  function onDrop(e) {
    e.stopPropagation();
    this.style.borderTop = '';
    if (dragSrc !== this) {
      const all = Array.from(tbody.querySelectorAll('tr.regra-row'));
      const si = all.indexOf(dragSrc);
      const di = all.indexOf(this);
      if (si < di) tbody.insertBefore(dragSrc, this.nextSibling);
      else tbody.insertBefore(dragSrc, this);
      
      // Auto Gravar
      _saveOrder();
    }
    return false;
  }
  function onDragEnd() {
    this.style.opacity = '1';
    this.style.background = '';
    tbody.querySelectorAll('tr.regra-row').forEach(r => r.style.borderTop = '');
  }

  function _saveOrder() {
    const rows = Array.from(tbody.querySelectorAll('tr.regra-row'));
    const ordens = rows.map((r, i) => ({ id: parseInt(r.dataset.id), prioridade: (i+1)*10 }));
    
    // Atualiza badges visuais ao vivo
    rows.forEach((r, i) => {
      const span = r.querySelector('.regra-pri');
      if (span) {
          span.textContent = (i+1)*10;
          span.classList.add('bg-success');
          span.classList.remove('bg-dark');
          setTimeout(() => { span.classList.remove('bg-success'); span.classList.add('bg-dark'); }, 1000);
      }
    });
    
    const csrf = document.querySelector('input[name="csrf_token"]')?.value || '';
    fetch('/api/regras/reordenar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify({ ordens })
    }).then(r => r.json()).then(d => {
      if (d.ok && typeof showToast === 'function') showToast('Nova hierarquia salva na nuvem.', 'success');
    }).catch(() => {
      if(typeof showToast === 'function') showToast('Erro de sincronização.', 'danger');
    });
  }

  function initDrag() {
    tbody.querySelectorAll('tr.regra-row').forEach(row => {
      row.addEventListener('dragstart', onDragStart);
      row.addEventListener('dragover',  onDragOver);
      row.addEventListener('dragleave', onDragLeave);
      row.addEventListener('drop',      onDrop);
      row.addEventListener('dragend',   onDragEnd);
    });
  }
  initDrag();
})();
