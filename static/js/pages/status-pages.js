document.addEventListener('DOMContentLoaded', function(){
  document.querySelectorAll('[data-status-action="reload"]').forEach(function(btn){
    btn.addEventListener('click', function(){
      window.location.reload();
    });
  });
});
