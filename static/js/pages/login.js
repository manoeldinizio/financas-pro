(function(){
    var saved = localStorage.getItem('fp-theme');
    var prefers = window.matchMedia('(prefers-color-scheme: dark)').matches;
    var theme = saved || (prefers ? 'dark' : 'light');

    document.documentElement.setAttribute('data-theme', theme);
    document.documentElement.style.colorScheme = theme;

    function applySavedBrandPalette(){
        try {
            var palette = JSON.parse(localStorage.getItem('fp-brand-palette') || 'null');
            if (!palette || !palette.brand) return null;
            document.documentElement.style.setProperty('--brand', palette.brand);
            document.documentElement.style.setProperty('--brand-dk', palette.brand_dk || palette.brand);
            document.documentElement.style.setProperty('--brand-lt', palette.brand_lt || 'rgba(255,56,92,.12)');
            document.documentElement.style.setProperty('--brand-border', palette.brand_border || 'rgba(255,56,92,.25)');
            document.documentElement.style.setProperty('--brand-rgb', palette.brand_rgb || '255,56,92');
            return palette.brand;
        } catch(_) {
            return null;
        }
    }

    var lightBrand = applySavedBrandPalette()
        || getComputedStyle(document.documentElement).getPropertyValue('--brand').trim()
        || '#FF385C';

    function updateLabel(){
        var isDark = document.documentElement.getAttribute('data-theme') === 'dark';
        document.querySelectorAll('.dark-toggle-label').forEach(function(el){ el.textContent = isDark ? 'Modo Claro' : 'Modo Escuro'; });
        var icon = document.querySelector('#darkToggleLogin .bi');
        if(icon) icon.className = isDark ? 'bi bi-sun-fill' : 'bi bi-moon-stars-fill';
        var m = document.getElementById('metaThemeColor');
        if(m) m.setAttribute('content', isDark ? '#1F2937' : lightBrand);
    }

    updateLabel();

    var btn = document.getElementById('darkToggleLogin');
    if(btn) {
        btn.addEventListener('click', function(){
            var isDark = document.documentElement.getAttribute('data-theme') === 'dark';
            var next = isDark ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', next);
            document.documentElement.style.colorScheme = next;
            localStorage.setItem('fp-theme', next);
            updateLabel();
        });
    }
})();

window.toggleSenha = function toggleSenha(){
    var inp = document.getElementById('senha');
    var icon = document.getElementById('passIcon');
    if(!inp || !icon) return;

    if(inp.type === 'password'){
        inp.type = 'text';
        icon.className = 'bi bi-eye-slash';
    } else {
        inp.type = 'password';
        icon.className = 'bi bi-eye';
    }
};

var authForm = document.querySelector('form');
if(authForm){
    authForm.addEventListener('submit', function(){
        var btn = authForm.querySelector('button[type="submit"]');
        if(btn){
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Validando credenciais...';
        }
    });
}

if('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js', {scope: '/'}).catch(function(){});
}

var _deferredInstallPrompt = null;
window.addEventListener('beforeinstallprompt', function(e){
  e.preventDefault();
  _deferredInstallPrompt = e;
  var banner = document.getElementById('install-banner');
  if(banner) banner.classList.remove('d-none');
});

window.installPWA = function installPWA(){
  if(!_deferredInstallPrompt) return;
  _deferredInstallPrompt.prompt();
  _deferredInstallPrompt.userChoice.then(function(){
      _deferredInstallPrompt = null;
      var b = document.getElementById('install-banner');
      if(b) b.classList.add('d-none');
  });
};
