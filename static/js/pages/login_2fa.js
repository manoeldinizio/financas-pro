/* Extraído de templates/login_2fa.html */

// Novidade Mágica UX: Auto-Submit ao digitar o 6º dígito
document.addEventListener("DOMContentLoaded", function() {
    var input2fa = document.getElementById("codigo_2fa");
    var form2fa = document.getElementById("form2FA");
    var btnSubmit = document.getElementById("btnVerificar");
    
    if (input2fa && form2fa) {
        input2fa.addEventListener("input", function() {
            this.value = this.value.replace(/\D/g, '');
            
            if (this.value.length === 6) {
                btnSubmit.disabled = true;
                btnSubmit.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Autenticando sessão...';
                form2fa.submit();
            }
        });
    }
});
