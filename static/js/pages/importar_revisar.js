/* Extraído de templates/importar_revisar.html */

function prepSave(id){
    const f = document.getElementById('item_id_field');
    if(f) f.value = String(id);
    return true;
  }

  async function loadSubs(catId, itemId){
    const subSel = document.getElementById('sub_' + itemId);
    if(!subSel) return;

    const selected = subSel.getAttribute('data-selected');
    subSel.innerHTML = '<option value="">Sem subcategoria</option>';

    if(!catId) return;

    try{
      const res = await fpFetchJSON('/api/subcategorias/' + catId);
      const data = await res.json();
      const escHTML = s => String(s||'').replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
      for(const s of data){
        const opt = document.createElement('option');
        opt.value = s.id;
        opt.textContent = escHTML(s.nome);
        if(selected && String(s.id) === String(selected)) opt.selected = true;
        subSel.appendChild(opt);
      }
    } catch(e) {}
  }

  // Injecta Subcategorias instantaneamente
  document.querySelectorAll('.cat-select').forEach(sel => {
    const itemId = sel.getAttribute('data-item');
    loadSubs(sel.value, itemId);
    
    sel.addEventListener('change', () => {
      // Se mudar, a linha de perigo desaparece
      sel.classList.remove('border-danger');
      sel.classList.remove('text-danger');
      const subSel = document.getElementById('sub_' + itemId);
      if(subSel) subSel.setAttribute('data-selected','');
      loadSubs(sel.value, itemId);
    });
  });
