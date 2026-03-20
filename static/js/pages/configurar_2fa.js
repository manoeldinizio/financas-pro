/* Extraído de templates/configurar_2fa.html */

// Magia UX: Auto-Submit ao 6º dígito!
document.addEventListener("DOMContentLoaded", function() {
    var inp = document.getElementById("input-codigo-2fa");
    var form = document.getElementById("form-ativar-2fa");
    var btn = document.getElementById("btn-submit-2fa");
    
    if (inp && form) {
        inp.addEventListener("input", function() {
            this.value = this.value.replace(/\D/g, '');
            if (this.value.length === 6) {
                btn.disabled = true;
                btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Validando token...';
                form.submit();
            }
        });
    }
});
