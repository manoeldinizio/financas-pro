(function () {
  function isElement(node) {
    return node && node.nodeType === 1;
  }

  function wrapTables(root) {
    (root || document).querySelectorAll('table').forEach(function (table) {
      if (table.closest('.table-responsive')) return;
      if (table.classList.contains('table-no-responsive')) return;
      var wrapper = document.createElement('div');
      wrapper.className = 'table-responsive app-table-responsive';
      table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
    });
  }

  function enhanceButtons(root) {
    (root || document)
      .querySelectorAll('button, a.btn, input[type="submit"], input[type="button"]')
      .forEach(function (el) {
        if (el.classList.contains('btn-close')) return;
        if (el.classList.contains('nav-tab')) return;
        if (el.classList.contains('fab-btn')) return;
        if (el.classList.contains('fab-lancamento')) return;
        if (el.classList.contains('btn-pass-toggle')) return;
        el.classList.add('app-harmony-btn');
      });
  }

  function enhanceInputs(root) {
    (root || document)
      .querySelectorAll('input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="file"]), select, textarea')
      .forEach(function (el) {
        if (el.classList.contains('form-control') || el.classList.contains('form-select')) return;
        el.classList.add('app-harmony-input');
      });
  }

  function promotePageShell() {
    var main = document.querySelector('main.app-main');
    if (!main) return;
    Array.from(main.children).forEach(function (child) {
      if (!isElement(child)) return;
      if (child.matches('script, style, .modal, .offcanvas')) return;
      if (child.classList.contains('page-shell')) return;
      if (child.className && /(py-3|py-4|py-lg-4|container-fluid)/.test(child.className)) {
        child.classList.add('page-shell-auto');
      }
    });
  }

  function markScrollableSections(root) {
    (root || document).querySelectorAll('.table-responsive, .overflow-auto').forEach(function (el) {
      el.classList.add('app-scroll-shell');
    });
  }

  function enhance(root) {
    wrapTables(root);
    enhanceButtons(root);
    enhanceInputs(root);
    markScrollableSections(root);
    promotePageShell();
  }

  document.addEventListener('DOMContentLoaded', function () {
    enhance(document);
  });

  var observer = new MutationObserver(function (mutations) {
    mutations.forEach(function (mutation) {
      mutation.addedNodes.forEach(function (node) {
        if (!isElement(node)) return;
        enhance(node);
      });
    });
  });

  observer.observe(document.documentElement, { childList: true, subtree: true });
})();
