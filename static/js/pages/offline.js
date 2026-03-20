document.addEventListener('DOMContentLoaded', function(){
  var btn = document.getElementById('offlineRetry');
  if(btn){
    btn.addEventListener('click', function(){
      window.location.reload();
    });
  }

  window.addEventListener('online', function(){
    window.location.reload();
  });
});
