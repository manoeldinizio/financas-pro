/* Extraído de templates/categorias.html */

document.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('.cat-icon-placeholder').forEach(function(el) {
    if (typeof fpRenderIconCat === 'function') {
      el.outerHTML = fpRenderIconCat(el.dataset.nome, el.dataset.tipo, 28);
    }
  });
});
