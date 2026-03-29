/**
 * fpFetch - Wrapper Centralizado para fetch() com Error Handling
 * BUG-026 FIX - FinancasPro v53-stable
 */
async function fpFetch(url, options = {}) {
    const _btn = options._btn || null;
    const _btnOriginalHTML = _btn ? _btn.innerHTML : '';
    const _btnOriginalDisabled = _btn ? _btn.disabled : false;
    const _silent = options._silent || false;
    const _retries = options._retries || 0;
    const _retryDelay = options._retryDelay || 1000;
    const fetchOptions = { ...options };
    delete fetchOptions._btn;
    delete fetchOptions._silent;
    delete fetchOptions._retries;
    delete fetchOptions._retryDelay;
    let lastError = null;
    for (let attempt = 0; attempt <= _retries; attempt++) {
        try {
            const response = await fetch(url, fetchOptions);
            if (!response.ok) {
                let msg = 'Erro HTTP ' + response.status;
                if (response.status === 401) msg = 'Sessao expirada. Faca login novamente.';
                else if (response.status === 403) msg = 'Acesso negado.';
                else if (response.status === 404) msg = 'Recurso nao encontrado.';
                else if (response.status === 429) msg = 'Muitas requisicoes. Aguarde.';
                else if (response.status >= 500) msg = 'Erro no servidor. Tente novamente.';
                throw new Error(msg);
            }
            return response;
        } catch (error) {
            lastError = error;
            if (attempt < _retries) {
                console.warn('[fpFetch] Tentativa ' + (attempt + 1) + ' falhou. Retrying...', url);
                await new Promise(r => setTimeout(r, _retryDelay));
                continue;
            }
            console.error('[fpFetch] Falha em', url, error);
            if (_btn) { _btn.disabled = _btnOriginalDisabled; _btn.innerHTML = _btnOriginalHTML; }
            if (!_silent && typeof showToast === 'function') {
                showToast(error.message || 'Falha na comunicacao com o servidor.', 'danger');
            }
            return { ok: false, _fpError: true, status: 0, error: error.message || 'Network request failed',
                json: async () => ({ ok: false, erro: error.message || 'Erro de rede' }),
                text: async () => error.message || 'Network Error', blob: async () => new Blob() };
        }
    }
    return { ok: false, _fpError: true, error: 'Unknown', json: async () => ({ ok: false, erro: 'Erro' }) };
}
async function fpFetchJSON(url, options = {}) {
    const response = await fpFetch(url, options);
    if (response._fpError) return { ok: false, erro: response.error };
    try { return await response.json(); } catch (e) {
        console.error('[fpFetch] JSON parse error:', e);
        if (!options._silent && typeof showToast === 'function') showToast('Resposta invalida do servidor.', 'danger');
        return { ok: false, erro: 'Resposta invalida do servidor.' };
    }
}
async function fpFetchText(url, options = {}) {
    const response = await fpFetch(url, options);
    if (response._fpError) return null;
    try { return await response.text(); } catch (e) { return null; }
}
async function fpFetchBlob(url, options = {}) {
    const response = await fpFetch(url, options);
    if (response._fpError) return null;
    try { return await response.blob(); } catch (e) { return null; }
}
