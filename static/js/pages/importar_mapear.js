/* Extraído de templates/importar_mapear.html */

const radioValor = document.getElementById('modo_valor');
  const radioCredDeb = document.getElementById('modo_creddeb');
  const boxValor = document.getElementById('box_valor');
  const boxCred = document.getElementById('box_cred');
  const boxDeb = document.getElementById('box_deb');

  function syncModo(){
    if(radioCredDeb.checked){
      boxValor.classList.add('d-none');
      boxCred.classList.remove('d-none');
      boxDeb.classList.remove('d-none');
    } else {
      boxValor.classList.remove('d-none');
      boxCred.classList.add('d-none');
      boxDeb.classList.add('d-none');
    }
  }
  radioValor.addEventListener('change', syncModo);
  radioCredDeb.addEventListener('change', syncModo);
  syncModo();
