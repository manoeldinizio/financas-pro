/* Extraído de templates/alterar_senha.html */

function togglePass(inputId, iconId) {
  var inp = document.getElementById(inputId);
  var ico = document.getElementById(iconId);
  if (inp.type === 'password') { inp.type = 'text'; ico.className = 'bi bi-eye-slash text-dark'; }
  else { inp.type = 'password'; ico.className = 'bi bi-eye'; }
}

var nova = document.getElementById('inp-nova');
var conf = document.getElementById('inp-conf');
var rules = [
  {id:'req-len', test: function(v){return v.length >= 8;}},
  {id:'req-mai', test: function(v){return /[A-Z]/.test(v);}},
  {id:'req-min', test: function(v){return /[a-z]/.test(v);}},
  {id:'req-num', test: function(v){return /[0-9]/.test(v);}},
  {id:'req-esp', test: function(v){return /[^A-Za-z0-9]/.test(v);}},
];

nova.addEventListener('input', function() {
  rules.forEach(function(r) {
    var el = document.getElementById(r.id);
    if (!el) return;
    var ok = r.test(nova.value);
    el.style.color = ok ? 'var(--receita)' : 'var(--text-3)';
    el.querySelector('i').className = ok ? 'bi bi-check-circle-fill me-2' : 'bi bi-circle me-2';
  });
  checkMatch();
});

conf.addEventListener('input', checkMatch);

function checkMatch() {
  var hint = document.getElementById('match-hint');
  if (!conf.value) { hint.style.display = 'none'; return; }
  hint.style.display = 'block';
  if (nova.value === conf.value) {
    hint.innerHTML = '<span class="text-success"><i class="bi bi-check2-all me-1"></i>As senhas coincidem perfeitamente.</span>';
  } else {
    hint.innerHTML = '<span class="text-danger"><i class="bi bi-x-octagon-fill me-1"></i>Atenção: As senhas estão divergentes!</span>';
  }
}
