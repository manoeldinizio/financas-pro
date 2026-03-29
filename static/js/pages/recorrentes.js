/* Extraído de templates/recorrentes.html */

function toggleFrequenciaOpts() {
  const freq = document.getElementById('sel_frequencia').value;
  const blocoMes = document.getElementById('bloco_dia_mes');
  const blocoSem = document.getElementById('bloco_dia_semana');
  const blocoAnual = document.getElementById('bloco_mes_anual');
  const labelDia = document.getElementById('label_dia_mes');
  const inputDia = document.getElementById('dia_vencimento');

  if (freq === 'mensal') {
    blocoMes.style.display = '';
    blocoSem.style.display = 'none';
    blocoAnual.style.display = 'none';
    labelDia.textContent = 'Dia da execução';
    inputDia.required = true;
  } else if (freq === 'semanal') {
    blocoMes.style.display = 'none';
    blocoSem.style.display = '';
    blocoAnual.style.display = 'none';
    inputDia.required = false;
  } else {
    blocoMes.style.display = '';
    blocoSem.style.display = 'none';
    blocoAnual.style.display = '';
    labelDia.textContent = 'Dia do vencimento anual';
    inputDia.required = true;
  }
}

async function carregarSubcategorias() {
  const idCategoria = document.getElementById('id_categoria').value;
  const selectSub = document.getElementById('id_subcategoria');
  selectSub.innerHTML = '<option value="">Carregando...</option>';
  selectSub.disabled = true;
  if (!idCategoria) {
    selectSub.innerHTML = '<option value="">Selecione a categoria primeiro</option>';
    return;
  }
  try {
    const resp = await fpFetchJSON(`/api/subcategorias/${idCategoria}`);
    const data = await resp.json();
    selectSub.innerHTML = '<option value="">Sem subcategoria</option>';
    (data || []).forEach(item => {
      const op = document.createElement('option');
      op.value = item.id;
      op.textContent = item.nome;
      selectSub.appendChild(op);
    });
    selectSub.disabled = false;
  } catch (e) {
    selectSub.innerHTML = '<option value="">Não foi possível carregar</option>';
  }
}

document.addEventListener('DOMContentLoaded', toggleFrequenciaOpts);
