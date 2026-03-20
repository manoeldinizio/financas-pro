/* Extraído de templates/transferencias.html */

document.addEventListener('DOMContentLoaded', () => {
  const inp = document.getElementById('data_transf');
  if (inp && !inp.value) { inp.value = localDateStr(); }
});

function validarTransferencia() {
  const orig = document.getElementById('selOrigem').value;
  const dest = document.getElementById('selDestino').value;
  if (!orig || !dest) { showToast('Selecione as contas de Origem e Destino.', 'warning'); return false; }
  if (orig === dest)  { showToast('Aviso: Você está tentando transferir dinheiro para a mesma conta bancária.', 'danger'); return false; }
  return true;
}
