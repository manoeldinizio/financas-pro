/* Extraído de templates/redefinir_senha.html */

function toggleNovaSenha() {
    var i = document.getElementById('nova-senha');
    var ic = document.getElementById('novaPassIcon');
    if(i.type === 'password'){
        i.type = 'text'; ic.className = 'bi bi-eye-slash';
    } else {
        i.type = 'password'; ic.className = 'bi bi-eye';
    }
}

(function(){
  var inp = document.getElementById('nova-senha');
  if(!inp) return;
  
  var rules = [
    {id:'req-len', test: function(v){return v.length >= 8;}},
    {id:'req-mai', test: function(v){return /[A-Z]/.test(v);}},
    {id:'req-num', test: function(v){return /[0-9]/.test(v);}}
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
