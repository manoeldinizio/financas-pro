document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('main table').forEach((table) => {
    if (table.closest('.table-responsive, .table-responsive-mobile, .fp-table-wrap')) return;
    const wrap = document.createElement('div');
    wrap.className = 'fp-table-wrap';
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
  });
});
