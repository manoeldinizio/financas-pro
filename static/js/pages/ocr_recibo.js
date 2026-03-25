/* Extraído de templates/ocr_recibo.html */

const dropZone = document.getElementById('drop-zone');
const fileInput = document.getElementById('file-input');
const uploadCard = document.getElementById('upload-card');
const loadingZone = document.getElementById('loading-zone');
const resultZone = document.getElementById('result-zone');
const ocrSubcategoriasMap = window.ocrSubcategoriasMap || {};
let ocrAiFeedback = null;

dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.style.borderColor = 'var(--purple)'; dropZone.style.backgroundColor = 'rgba(124,58,237,.05)'; });
dropZone.addEventListener('dragleave', () => { dropZone.style.borderColor = 'var(--border)'; dropZone.style.backgroundColor = 'var(--surface-2)'; });
dropZone.addEventListener('drop', (e) => { e.preventDefault(); if (e.dataTransfer.files.length) processarImagem(e.dataTransfer.files[0]); });
fileInput.addEventListener('change', (e) => { if (e.target.files.length) processarImagem(e.target.files[0]); });

async function carregarSubcategoriasOCR(catId, selectedId = '') {
    const select = document.getElementById('res-subcategoria');
    if (!select) return;
    select.innerHTML = '<option value="">Sem subcategoria</option>';
    if (!catId) return;
    let itens = Array.isArray(ocrSubcategoriasMap[String(catId)]) ? ocrSubcategoriasMap[String(catId)] : null;
    if (!itens) {
        try {
            const resp = await fetch(`/api/subcategorias/${catId}`);
            itens = await resp.json();
        } catch (e) {
            itens = [];
        }
    }
    (itens || []).forEach((sub) => {
        const opt = document.createElement('option');
        opt.value = sub.id;
        opt.textContent = sub.nome;
        if (String(sub.id) === String(selectedId || '')) opt.selected = true;
        select.appendChild(opt);
    });
}

function resetarOCR() {
    resultZone.classList.add('d-none');
    uploadCard.classList.remove('d-none');
    fileInput.value = '';
    ocrAiFeedback = null;
}

function processarImagem(file) {
    if (!file.type.startsWith('image/')) { showToast('Formato inválido. Por favor, selecione uma imagem.', 'danger'); return; }

    uploadCard.classList.add('d-none');
    loadingZone.classList.remove('d-none');

    const reader = new FileReader();
    reader.onload = function(e) {
        const base64Img = e.target.result;

        fetch('/api/ocr/processar', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
            body: JSON.stringify({ imagem: base64Img })
        })
        .then(res => res.json())
        .then(async (data) => {
            loadingZone.classList.add('d-none');
            if (data.erro) {
                showToast(data.erro, 'danger');
                resetarOCR();
            } else {
                resultZone.classList.remove('d-none');
                document.getElementById('res-descricao').value = data.descricao || '';
                document.getElementById('res-data').value = data.data || localDateStr();

                if (data.valor) {
                    let v = String(data.valor);
                    while (v.length < 3) v = '0' + v;
                    let reais = v.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, '.');
                    document.getElementById('res-valor').value = (reais || '0') + ',' + v.slice(-2);
                }
                if (data.id_categoria) {
                    document.getElementById('res-categoria').value = data.id_categoria;
                    await carregarSubcategoriasOCR(data.id_categoria, data.id_subcategoria || '');
                    document.getElementById('ocr-ai-hint').textContent = `Sugestão: ${data.nome_categoria || ''}${data.nome_subcategoria ? ' › ' + data.nome_subcategoria : ''}${data.fonte_categoria ? ' · ' + data.fonte_categoria : ''}${data.auto_aprovavel ? ' · alta confiança' : ''}`;
                    ocrAiFeedback = {
                        id_categoria_sugerida: data.id_categoria,
                        id_subcategoria_sugerida: data.id_subcategoria || null,
                        fonte_sugestao: data.fonte_categoria || 'ocr',
                        confianca_sugestao: data.confianca || 0,
                    };
                } else {
                    ocrAiFeedback = null;
                }
                showToast('Leitura concluída com sucesso! Verifique os dados.', 'success');
            }
        })
        .catch(() => {
            loadingZone.classList.add('d-none');
            showToast('Falha na comunicação com o motor OCR.', 'danger');
            resetarOCR();
        });
    };
    reader.readAsDataURL(file);
}

document.getElementById('form-salvar').addEventListener('submit', function(e) {
    e.preventDefault();
    const btn = this.querySelector('button[type="submit"]');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Registrando...';

    const rawValor = document.getElementById('res-valor').value.replace(/\D/g, '');
    const payload = {
        descricao: document.getElementById('res-descricao').value,
        valor: parseInt(rawValor || '0', 10),
        data: document.getElementById('res-data').value,
        id_categoria: document.getElementById('res-categoria').value,
        id_subcategoria: document.getElementById('res-subcategoria').value,
        meio_pagamento: document.getElementById('res-meio').value,
        ai_feedback: ocrAiFeedback,
    };

    fetch('/api/ocr/salvar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
        body: JSON.stringify(payload)
    })
    .then(r => r.json())
    .then((data) => {
        if (data.erro) {
            showToast(data.erro, 'danger');
            btn.disabled = false;
            btn.innerHTML = '<i class="bi bi-hdd-fill me-2"></i> Confirmar e Salvar Registro';
        } else {
            showToast(data.mensagem, 'success');
            setTimeout(() => window.location.href = '/lancamentos', 1500);
        }
    })
    .catch(() => {
        showToast('Falha na comunicação com o servidor. Verifique sua conexão.', 'danger');
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-hdd-fill me-2"></i> Confirmar e Salvar Registro';
    });
});

document.getElementById('res-categoria')?.addEventListener('change', (e) => {
    carregarSubcategoriasOCR(e.target.value || '', '');
    if (!e.target.value) document.getElementById('ocr-ai-hint').textContent = 'A IA pode preencher categoria e subcategoria automaticamente.';
});
