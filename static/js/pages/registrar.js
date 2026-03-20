/* Extraído de templates/registrar.html */

function toggleRegSenha() {
    var i = document.getElementById('reg-senha');
    var ic = document.getElementById('regPassIcon');
    if(i.type === 'password'){
        i.type = 'text'; ic.className = 'bi bi-eye-slash';
    } else {
        i.type = 'password'; ic.className = 'bi bi-eye';
    }
}

(function(){
  var inp = document.getElementById('reg-senha');
  if(!inp) return;
  
  var rules = [
    {id:'req-len', test: function(v){return v.length >= 8;}},
    {id:'req-mai', test: function(v){return /[A-Z]/.test(v);}},
    {id:'req-min', test: function(v){return /[a-z]/.test(v);}},
    {id:'req-num', test: function(v){return /[0-9]/.test(v);}},
    {id:'req-esp', test: function(v){return /[^A-Za-z0-9]/.test(v);}},
  ];
  
  inp.addEventListener('input', function(){
    rules.forEach(function(r){
      var el = document.getElementById(r.id);
      if(!el) return;
      var ok = r.test(inp.value);
      el.style.color = ok ? '#00A699' : 'var(--text-3)';
      el.querySelector('i').className = ok ? 'bi bi-check-circle-fill me-1' : 'bi bi-circle me-1';
    });
  });
})();
