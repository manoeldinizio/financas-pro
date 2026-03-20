/* Extraído de templates/faturas.html */

document.addEventListener('DOMContentLoaded', () => {
  const hoje = localDateStr();
  document.querySelectorAll('input[type="date"][id^="pg_"]').forEach(el => {
    if (!el.value) el.value = hoje;
  });
});
