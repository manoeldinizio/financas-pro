/* Extraído de templates/telegram_config.html */

function _getHeaders() {
  return {
    'Content-Type': 'application/json',
    'X-CSRFToken': getCsrfToken()
  };
}

async function carregarStatus() {
  const bdg = document.getElementById('bot-status-badge');
  try {
    const r = await fpFetchJSON('/telegram/status', { method: 'GET', headers: _getHeaders() });
    const d = await r.json();
    
    // Atualiza a Badge Principal
    if (d.bot_ok) {
      bdg.className = 'badge bg-success px-3 py-2 rounded-pill shadow-sm';
      bdg.innerHTML = '<i class="bi bi-check-circle-fill me-1"></i>Servidor Online';
    } else {
      bdg.className = 'badge bg-warning text-dark px-3 py-2 rounded-pill shadow-sm';
      bdg.innerHTML = '<i class="bi bi-exclamation-triangle-fill me-1"></i>Bot Desconectado';
    }

    // Renderiza a lista de Aparelhos do Usuário
    renderDispositivos(d.chats);
    
    // Renderiza a Tabela de Admin se existir
    if (d.admin_users) {
        const tbody = document.getElementById('admin-users-list');
        const count = document.getElementById('admin-users-count');
        if (tbody && count) {
            count.textContent = d.admin_users.length;
            if (d.admin_users.length === 0) {
                tbody.innerHTML = '<tr><td colspan="3" class="text-center text-muted py-4">Nenhum utilizador conectado ao bot no momento.</td></tr>';
            } else {
                const _escH_tg = s => String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
                tbody.innerHTML = d.admin_users.map(u => `
                    <tr>
                        <td class="ps-4 fw-bold text-dark">${_escH_tg(u.nome || 'Usuário do Sistema')}</td>
                        <td><span class="badge bg-light text-dark border font-monospace">${_escH_tg(String(u.chat_id||''))}</span></td>
                        <td class="pe-4 text-end text-success fw-bold small"><i class="bi bi-check-circle-fill me-1"></i>Sincronizado</td>
                    </tr>
                `).join('');
            }
        }
    }

  } catch(e) { 
      bdg.className = 'badge bg-danger px-3 py-2 rounded-pill shadow-sm';
      bdg.innerHTML = '<i class="bi bi-wifi-off me-1"></i>Sem Comunicação';
      const c = document.getElementById('chats-container');
      if(c) c.innerHTML = '<div class="alert alert-danger mb-0 border-0"><i class="bi bi-x-circle-fill me-2"></i>Falha ao carregar dispositivos.</div>';
  }
}

function renderDispositivos(chats) {
    const container = document.getElementById('chats-container');
    if(!container) return;
    
    if (!chats || chats.length === 0) {
        container.innerHTML = '<div class="alert alert-warning mb-0 border-0 shadow-sm fw-bold"><i class="bi bi-info-circle-fill me-2"></i>Nenhum dispositivo autorizado. Gere um token acima.</div>';
        return;
    }

    let html = '';
    chats.forEach(c => {
        html += `
        <div class="p-4 bg-white border rounded-4 shadow-sm mb-3">
            <div class="d-flex flex-wrap justify-content-between align-items-center mb-3 gap-2">
                <div>
                    <div class="fw-bold text-dark"><i class="bi bi-phone-vibrate text-primary me-2"></i>Sessão Criptografada</div>
                    <div class="text-muted small font-monospace">ID Telegram: ${c.chat_id}</div>
                </div>
                <button class="btn btn-sm btn-outline-danger rounded-pill fw-bold" onclick="desvincular('${c.chat_id}')">
                    <i class="bi bi-trash3-fill me-1"></i>Revogar Acesso
                </button>
            </div>
            
            <div class="border-top pt-3 mt-3">
                <div class="fw-bold text-dark small mb-2 text-uppercase" style="letter-spacing:1px;"><i class="bi bi-bell-fill text-warning me-2"></i>Permissões de Notificação (Push)</div>
                <form onchange="salvarNotificacoes('${c.chat_id}', this)" class="d-flex flex-column gap-2 mt-3">
                    <div class="form-check form-switch m-0">
                        <input class="form-check-input" type="checkbox" name="notif_vencimentos" id="nv_${c.chat_id}" ${c.notif_vencimentos ? 'checked' : ''}>
                        <label class="form-check-label small text-muted fw-bold ms-2 mt-1" for="nv_${c.chat_id}">Vencimentos Iminentes</label>
                    </div>
                    <div class="form-check form-switch m-0">
                        <input class="form-check-input" type="checkbox" name="notif_orcamento" id="no_${c.chat_id}" ${c.notif_orcamento ? 'checked' : ''}>
                        <label class="form-check-label small text-muted fw-bold ms-2 mt-1" for="no_${c.chat_id}">Alerta de Teto Orçamentário</label>
                    </div>
                    <div class="form-check form-switch m-0">
                        <input class="form-check-input" type="checkbox" name="notif_semanal" id="ns_${c.chat_id}" ${c.notif_semanal ? 'checked' : ''}>
                        <label class="form-check-label small text-muted fw-bold ms-2 mt-1" for="ns_${c.chat_id}">Balanço Executivo Semanal</label>
                    </div>
                    <div class="form-check form-switch m-0">
                        <input class="form-check-input" type="checkbox" name="notif_lancamento" id="nl_${c.chat_id}" ${c.notif_lancamento ? 'checked' : ''}>
                        <label class="form-check-label small text-muted fw-bold ms-2 mt-1" for="nl_${c.chat_id}">Recibos de Lançamento em Tempo Real</label>
                    </div>
                </form>
            </div>
        </div>`;
    });
    container.innerHTML = html;
}

async function gerarCodigo() {
    const btn = document.getElementById('btn-gerar');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Processando Criptografia...';

    try {
        const r = await fpFetchJSON('/api/telegram/gerar-codigo', { method: 'POST', headers: _getHeaders() });
        const d = await r.json();
        if (d.ok) {
            document.getElementById('token-display').textContent = d.codigo;
            document.getElementById('token-area').classList.remove('d-none');
            if (d.deep_link) {
                const linkEl = document.getElementById('deep-link-btn');
                linkEl.href = d.deep_link;
                linkEl.classList.remove('d-none');
            }
            if(typeof showToast === 'function') showToast('Token seguro gerado com sucesso.', 'success');
        } else {
            if(typeof showToast === 'function') showToast(d.erro || 'Falha ao processar código.', 'danger');
        }
    } catch(e) {
        if(typeof showToast === 'function') showToast('Falha na comunicação com o servidor.', 'danger');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-key-fill me-2"></i>Gerar Token de Autenticação';
    }
}

async function desvincular(chat_id) {
    if (!confirm('Esta ação revogará o acesso deste aparelho ao seu banco de dados financeiro. Deseja prosseguir?')) return;
    
    try {
        const r = await fpFetchJSON('/api/telegram/desvincular', {
            method: 'POST',
            headers: _getHeaders(),
            body: JSON.stringify({ chat_id: chat_id })
        });
        const d = await r.json();
        if (d.ok) {
            if(typeof showToast === 'function') showToast('Acesso revogado e aparelho desconectado.', 'success');
            carregarStatus();
        }
    } catch(e) {
        if(typeof showToast === 'function') showToast('Erro na remoção do aparelho.', 'danger');
    }
}

async function salvarNotificacoes(chat_id, formEl) {
    const data = {
        chat_id: chat_id,
        notif_vencimentos: formEl.querySelector('[name="notif_vencimentos"]').checked,
        notif_orcamento: formEl.querySelector('[name="notif_orcamento"]').checked,
        notif_semanal: formEl.querySelector('[name="notif_semanal"]').checked,
        notif_lancamento: formEl.querySelector('[name="notif_lancamento"]').checked
    };
    try {
        const r = await fpFetchJSON('/api/telegram/notificacoes', {
            method: 'POST',
            headers: _getHeaders(),
            body: JSON.stringify(data)
        });
        const d = await r.json();
        if (d.ok) {
            if(typeof showToast === 'function') showToast('Preferências de notificação salvas na nuvem!', 'success');
        } else {
            if(typeof showToast === 'function') showToast(d.erro || 'Falha na gravação.', 'danger');
        }
    } catch(e) {
        if(typeof showToast === 'function') showToast('Erro de comunicação com o servidor.', 'danger');
    }
}

async function registrarWebhook(event) {
  const btn = event.target.closest('.btn');
  const orig = btn.innerHTML;
  btn.disabled = true; 
  btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2 text-info"></span>Injetando Webhook...';
  
  try {
      const r = await fpFetchJSON('/telegram/registrar-webhook', { method: 'POST', headers: _getHeaders() });
      const d = await r.json();
      const res = document.getElementById('webhook-result');
      res.classList.remove('d-none');
      res.innerHTML = d.ok ? '<i class="bi bi-check-circle-fill text-success me-2"></i>Canal Webhook estabelecido com a nuvem.' : `<i class="bi bi-x-circle-fill text-danger me-2"></i>Falha no processo.`;
  } catch(e) {
      const res = document.getElementById('webhook-result');
      res.classList.remove('d-none');
      res.innerHTML = '<i class="bi bi-x-circle-fill text-danger me-2"></i>Erro de conexão com a API.';
  } finally {
      btn.disabled = false; 
      btn.innerHTML = orig;
      carregarStatus();
  }
}

async function registrarComandos(event) {
  const btn = event.target.closest('.btn');
  const orig = btn.innerHTML;
  btn.disabled = true; 
  btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2 text-warning"></span>Sincronizando Comandos...';
  
  try {
      const r = await fpFetchJSON('/telegram/registrar-comandos', { method: 'POST', headers: _getHeaders() });
      const d = await r.json();
      const res = document.getElementById('webhook-result');
      res.classList.remove('d-none');
      res.innerHTML = d.ok ? '<i class="bi bi-check-circle-fill text-success me-2"></i>Menu operacional atualizado no Telegram.' : `<i class="bi bi-x-circle-fill text-danger me-2"></i>Erro de sincronização.`;
  } catch(e) {
      const res = document.getElementById('webhook-result');
      res.classList.remove('d-none');
      res.innerHTML = '<i class="bi bi-x-circle-fill text-danger me-2"></i>Erro de conexão com a API.';
  } finally {
      btn.disabled = false; 
      btn.innerHTML = orig;
  }
}

// Inicializar a busca de status no carregamento
document.addEventListener('DOMContentLoaded', carregarStatus);
