/**
 * FinançasPro — Sistema de Dicas de Primeiro Acesso
 * Versão: v30 | 06/03/2026
 *
 * Exibe toasts de orientação na primeira vez que o usuário
 * acessa cada seção do sistema. Estado armazenado em localStorage
 * com chave prefixada por user_id para funcionar por conta.
 *
 * Uso nos templates: defina window.FP_PAGE_KEY = 'chave_da_pagina'
 * antes de carregar este script (ou via data-page-key no <body>).
 */

(function () {
  'use strict';

  /* ------------------------------------------------------------------ */
  /*  Catálogo de dicas por page_key                                     */
  /* ------------------------------------------------------------------ */
  var DICAS = {

    dashboard: {
      titulo: '👋 Bem-vindo ao seu Painel!',
      passos: [
        '📊 Aqui você vê um resumo completo das suas finanças do mês.',
        '💰 Os cards no topo mostram saldo, receitas e despesas do período.',
        '📈 O gráfico de barras compara suas receitas e despesas mês a mês.',
        '🔔 O ícone de sino no canto superior mostra suas notificações.',
        '➕ Use o botão flutuante <b>+</b> para lançar uma transação rapidamente.'
      ]
    },

    lancamentos: {
      titulo: '📝 Registre suas transações',
      passos: [
        '💵 Clique em <b>+ Novo Lançamento</b> para registrar receitas ou despesas.',
        '🔍 Use a barra de busca e os filtros para localizar lançamentos antigos.',
        '✏️ Clique em qualquer lançamento para editar ou excluir.',
        '🔁 Marque como <b>Recorrente</b> para repetir automaticamente todo mês.',
        '📌 Lançamentos <b>pendentes</b> aparecem em amarelo — confirme quando pagar.'
      ]
    },

    lancar_texto: {
      titulo: '🤖 Lançamento por Linguagem Natural',
      passos: [
        '💬 Digite em texto livre, ex.: <i>"Paguei 45 reais de almoço hoje no débito"</i>.',
        '🧠 A IA identifica valor, categoria, data e forma de pagamento automaticamente.',
        '✅ Revise os campos detectados antes de salvar — você pode ajustar qualquer um.',
        '⚡ Ideal para registrar gastos rapidamente pelo celular ou pelo Telegram.',
        '📖 Quanto mais descritivo for o texto, mais precisa a detecção.'
      ]
    },

    conta_cartao: {
      titulo: '🏦 Contas e Cartões',
      passos: [
        '➕ Cadastre suas contas bancárias e cartões de crédito aqui.',
        '💳 Para cartões de crédito, defina o <b>limite</b> e o <b>dia de vencimento</b>.',
        '🔄 Use <b>Transferências</b> para mover dinheiro entre contas sem gerar despesa.',
        '📊 O saldo exibido é calculado automaticamente com base nos lançamentos.',
        '🎨 Escolha uma cor para cada conta — fica mais fácil identificar na lista.'
      ]
    },

    faturas: {
      titulo: '💳 Gestão de Faturas',
      passos: [
        '📅 As faturas são agrupadas por mês de vencimento do seu cartão.',
        '✅ Clique em <b>Pagar Fatura</b> para registrar o pagamento e quitar os lançamentos.',
        '🔍 Veja o detalhamento de todas as despesas dentro de cada fatura.',
        '⚠️ Lançamentos sem fatura definida aparecem como <b>Pendentes</b>.',
        '💡 Você pode lançar despesas diretamente em uma fatura específica.'
      ]
    },

    orcamento: {
      titulo: '📊 Controle de Orçamento',
      passos: [
        '🎯 Defina um limite mensal de gastos para cada categoria.',
        '📉 A barra colorida mostra quanto do orçamento já foi usado.',
        '🔴 Quando ultrapassar 90% do limite, você recebe um alerta automático.',
        '📋 Categorias sem orçamento definido aparecem na seção <b>Sem Limite</b>.',
        '💡 Revise seu orçamento todo mês com base no relatório do mês anterior.'
      ]
    },

    metas: {
      titulo: '🎯 Metas Financeiras',
      passos: [
        '💡 Crie metas como <b>"Reserva de emergência"</b> ou <b>"Viagem para Europa"</b>.',
        '💰 Defina o valor alvo e a data de conclusão para acompanhar o progresso.',
        '➕ Use <b>Aportar</b> para registrar depósitos na sua meta.',
        '🔄 Aportes automáticos debitam de uma conta toda vez que você registra.',
        '📊 O gráfico de progresso mostra quanto falta para atingir cada meta.'
      ]
    },

    envelopes: {
      titulo: '✉️ Carteiras Virtuais (Envelopes)',
      passos: [
        '💡 Envelopes são "caixinhas" virtuais para separar seu dinheiro por finalidade.',
        '🏷️ Crie envelopes como <b>Mercado</b>, <b>Lazer</b>, <b>Saúde</b>, etc.',
        '💵 Aloque valores do seu saldo para cada envelope todo mês.',
        '📊 Acompanhe quanto já gastou em cada envelope no período.',
        '⚡ Ideal para quem usa a metodologia dos envelopes de dinheiro físico.'
      ]
    },

    acertos: {
      titulo: '🤝 Divisão de Despesas',
      passos: [
        '👥 Registre despesas compartilhadas com amigos, familiares ou colegas.',
        '➕ Crie um <b>Acerto</b>, adicione os participantes e divida os valores.',
        '📊 O sistema calcula automaticamente quem deve pagar a quem.',
        '✅ Marque um acerto como <b>Pago</b> quando a divisão for quitada.',
        '💡 Útil para viagens em grupo, aluguel dividido ou conta de restaurante.'
      ]
    },

    relatorio_mes: {
      titulo: '📈 Relatório Mensal',
      passos: [
        '📅 Selecione o mês e ano no topo para analisar períodos anteriores.',
        '🥧 O gráfico de pizza mostra a distribuição dos gastos por categoria.',
        '📊 Compare receitas, despesas e saldo do período selecionado.',
        '🔍 Expanda cada categoria para ver os lançamentos individuais.',
        '📤 Use o botão <b>Exportar</b> para salvar o relatório em Excel ou PDF.'
      ]
    },

    relatorio_anual: {
      titulo: '📅 Relatório Anual',
      passos: [
        '🗓️ Visão consolidada de todos os meses do ano selecionado.',
        '📈 Gráfico de evolução patrimonial mês a mês ao longo do ano.',
        '📊 Compare receitas e despesas de cada mês em um só lugar.',
        '💡 Identifique os meses com maior gasto e ajuste seu planejamento.',
        '🔄 Alterne entre anos usando os botões de navegação no topo.'
      ]
    },

    patrimonio: {
      titulo: '🏠 Patrimônio Líquido',
      passos: [
        '📋 Cadastre seus bens: imóveis, veículos, investimentos, etc.',
        '💰 O patrimônio líquido = total de ativos − total de dívidas.',
        '📸 O sistema registra um <b>snapshot</b> mensal para acompanhar a evolução.',
        '📈 O gráfico mostra a tendência do seu patrimônio ao longo do tempo.',
        '🔄 Atualize os valores periodicamente para manter os dados precisos.'
      ]
    },

    recorrentes: {
      titulo: '🔁 Assinaturas e Recorrências',
      passos: [
        '📋 Liste aqui todas suas assinaturas: streaming, academia, planos, etc.',
        '📅 O sistema cria lançamentos automaticamente na data de vencimento.',
        '⚠️ Recorrências com vencimento nos próximos 7 dias são destacadas.',
        '✏️ Edite ou pause uma recorrência a qualquer momento.',
        '💡 Revise suas assinaturas periodicamente — serviços esquecidos custam caro!'
      ]
    },

    assistente: {
      titulo: '🤖 Assistente IA',
      passos: [
        '💬 Faça perguntas sobre suas finanças em linguagem natural.',
        '📊 Exemplos: <i>"Quanto gastei em alimentação este mês?"</i> ou <i>"Qual minha maior despesa?"</i>.',
        '🧠 A IA analisa seus dados para dar respostas contextualizadas.',
        '💡 Peça sugestões: <i>"Como posso economizar mais?"</i>.',
        '🔒 Seus dados nunca saem do seu servidor — a IA é processada localmente ou via API configurada.'
      ]
    },

    importar: {
      titulo: '📥 Importar Extrato',
      passos: [
        '📂 Suporte a arquivos <b>CSV</b> e <b>OFX</b> (exportados do seu banco).',
        '🔍 Após upload, você mapeia as colunas (data, valor, descrição).',
        '🏷️ O sistema sugere categorias automaticamente pelas regras cadastradas.',
        '✅ Revise cada lançamento antes de confirmar a importação.',
        '⚙️ Configure <b>Regras de Importação</b> para categorização automática futura.'
      ]
    },

    config: {
      titulo: '⚙️ Configurações',
      passos: [
        '🎨 Personalize o tema de cores e o layout do painel.',
        '🔔 Configure alertas de orçamento, vencimentos e notificações push.',
        '🤖 Habilite a IA e escolha o provedor (OpenAI ou Gemini).',
        '💱 Defina sua moeda padrão e preferências de exibição.',
        '🔒 Gerencie a autenticação de dois fatores (2FA) para mais segurança.'
      ]
    },

    notificacoes: {
      titulo: '🔔 Central de Notificações',
      passos: [
        '📋 Veja todas as notificações do sistema em um só lugar.',
        '✅ Clique em uma notificação para marcá-la como lida.',
        '🔕 Use <b>Marcar todas como lidas</b> para limpar a lista rapidamente.',
        '⚙️ Ajuste quais alertas você recebe em <b>Configurações</b>.',
        '📱 Ative notificações push para receber alertas mesmo com o navegador fechado.'
      ]
    },

    telegram_config: {
      titulo: '✈️ Integração com Telegram',
      passos: [
        '🤖 Gere um código de vinculação e envie para o bot no Telegram.',
        '💬 Use <b>/ajuda</b> no bot para ver todos os comandos disponíveis.',
        '💰 <b>/saldo</b> — veja seu saldo atual; <b>/resumo</b> — resumo do mês.',
        '📝 <b>/lancar</b> — registre uma transação pelo Telegram.',
        '🔔 Configure quais notificações você quer receber via Telegram.'
      ]
    },

    auditoria: {
      titulo: '🔍 Log de Auditoria',
      passos: [
        '📋 Registro completo de todas as ações realizadas no sistema.',
        '👤 Veja quem criou, editou ou excluiu cada registro.',
        '🕐 Cada entrada tem data, hora e tipo de operação.',
        '🔍 Filtre por tipo de ação ou por período para investigar alterações.',
        '💡 Útil para identificar lançamentos acidentais ou alterações indesejadas.'
      ]
    },

    categorias: {
      titulo: '🏷️ Categorias e Subcategorias',
      passos: [
        '📂 Organize suas transações criando categorias personalizadas.',
        '🔽 Cada categoria pode ter subcategorias para maior detalhamento.',
        '✏️ Edite ou desative categorias sem perder os lançamentos vinculados.',
        '🎨 Escolha um ícone e cor para facilitar a identificação visual.',
        '💡 Categorias bem organizadas tornam os relatórios muito mais úteis.'
      ]
    },

    transferencias: {
      titulo: '🔄 Transferências entre Contas',
      passos: [
        '💸 Mova dinheiro entre suas contas sem gerar despesa ou receita.',
        '🏦 Selecione a conta de origem, destino e o valor.',
        '📅 Defina a data da transferência (pode ser retroativa).',
        '📊 Transferências aparecem nos extratos de ambas as contas.',
        '⚠️ Não use lançamentos comuns para transferências — o saldo ficaria incorreto.'
      ]
    },

    regras: {
      titulo: '⚙️ Regras de Importação',
      passos: [
        '🤖 Crie regras para categorizar automaticamente ao importar extratos.',
        '🔍 Defina palavras-chave que devem aparecer na descrição do lançamento.',
        '🏷️ Associe cada regra a uma categoria e subcategoria.',
        '✅ As regras são aplicadas durante a revisão da importação.',
        '💡 Quanto mais regras você criar, menos trabalho manual na importação.'
      ]
    }

  };

  /* ------------------------------------------------------------------ */
  /*  Funções principais                                                  */
  /* ------------------------------------------------------------------ */

  /**
   * Retorna o prefixo de storage para o usuário atual.
   * Usa o atributo data-user-id do <body> ou fallback "0".
   */
  function _userPrefix() {
    var uid = (document.body && document.body.getAttribute('data-user-id')) || '0';
    return 'fp_dica_u' + uid + '_';
  }

  /** Verifica se a dica da página já foi exibida */
  function _jaViu(pageKey) {
    try {
      return !!localStorage.getItem(_userPrefix() + pageKey);
    } catch (e) {
      return true; // se localStorage bloqueado, não exibe
    }
  }

  /** Marca a dica como vista */
  function _marcarVisto(pageKey) {
    try {
      localStorage.setItem(_userPrefix() + pageKey, '1');
    } catch (e) {}
  }

  /**
   * Cria e exibe o painel de dicas (toast rico).
   * Suporta múltiplos passos com navegação.
   */
  function _exibirDica(pageKey, dica) {
    if (_jaViu(pageKey)) return;

    var passos = dica.passos || [];
    var total = passos.length;
    var atual = 0;

    /* Container overlay leve */
    var overlay = document.createElement('div');
    overlay.id = 'fp-dica-overlay';
    overlay.style.cssText = [
      'position:fixed',
      'inset:0',
      'z-index:10500',
      'background:rgba(0,0,0,.45)',
      'display:flex',
      'align-items:flex-end',
      'justify-content:center',
      'padding:0 12px 24px',
      'animation:fpDicaFadeIn .3s ease'
    ].join(';');

    /* Card principal */
    var card = document.createElement('div');
    card.style.cssText = [
      'background:var(--surface-1,#fff)',
      'border-radius:24px',
      'padding:24px 24px 20px',
      'width:100%',
      'max-width:440px',
      'box-shadow:0 20px 60px rgba(0,0,0,.25)',
      'animation:fpDicaSlideUp .35s cubic-bezier(.22,.68,0,1.2)',
      'position:relative',
      'font-family:inherit'
    ].join(';');

    /* Barra de progresso */
    var progressBar = document.createElement('div');
    progressBar.style.cssText = 'display:flex;gap:4px;margin-bottom:16px;';
    for (var i = 0; i < total; i++) {
      var seg = document.createElement('div');
      seg.className = 'fp-dica-seg';
      seg.dataset.idx = i;
      seg.style.cssText = [
        'flex:1',
        'height:3px',
        'border-radius:2px',
        'background:' + (i === 0 ? 'var(--brand,#FF385C)' : 'var(--border,#e5e7eb)'),
        'transition:background .3s'
      ].join(';');
      progressBar.appendChild(seg);
    }

    /* Ícone + Título */
    var header = document.createElement('div');
    header.style.cssText = 'display:flex;align-items:center;justify-content:space-between;margin-bottom:12px;';

    var titulo = document.createElement('h6');
    titulo.style.cssText = 'margin:0;font-weight:800;font-size:1rem;color:var(--text-1,#111);';
    titulo.innerHTML = dica.titulo;

    var btnFechar = document.createElement('button');
    btnFechar.style.cssText = [
      'background:var(--surface-3,#f3f4f6)',
      'border:none',
      'border-radius:50%',
      'width:32px',
      'height:32px',
      'cursor:pointer',
      'display:flex',
      'align-items:center',
      'justify-content:center',
      'color:var(--text-2,#6b7280)',
      'font-size:1rem',
      'flex-shrink:0'
    ].join(';');
    btnFechar.innerHTML = '✕';
    btnFechar.title = 'Fechar dica';

    header.appendChild(titulo);
    header.appendChild(btnFechar);

    /* Conteúdo do passo */
    var conteudo = document.createElement('div');
    conteudo.style.cssText = [
      'font-size:.9rem',
      'line-height:1.55',
      'color:var(--text-1,#374151)',
      'min-height:48px',
      'margin-bottom:18px',
      'transition:opacity .2s'
    ].join(';');
    conteudo.innerHTML = passos[0] || '';

    /* Contador */
    var contador = document.createElement('div');
    contador.style.cssText = 'font-size:.75rem;color:var(--text-3,#9ca3af);font-weight:600;margin-bottom:14px;';
    contador.textContent = '1 de ' + total;

    /* Botões de navegação */
    var nav = document.createElement('div');
    nav.style.cssText = 'display:flex;gap:10px;align-items:center;';

    var btnPrev = document.createElement('button');
    btnPrev.style.cssText = [
      'flex:0 0 auto',
      'padding:9px 18px',
      'border-radius:12px',
      'border:1.5px solid var(--border,#e5e7eb)',
      'background:transparent',
      'color:var(--text-2,#6b7280)',
      'font-size:.85rem',
      'font-weight:600',
      'cursor:pointer',
      'display:none'
    ].join(';');
    btnPrev.textContent = '← Anterior';

    var btnNext = document.createElement('button');
    btnNext.style.cssText = [
      'flex:1',
      'padding:10px',
      'border-radius:12px',
      'border:none',
      'background:var(--brand,#FF385C)',
      'color:#fff',
      'font-size:.875rem',
      'font-weight:700',
      'cursor:pointer'
    ].join(';');
    btnNext.textContent = total > 1 ? 'Próxima dica →' : 'Entendido! ✓';

    nav.appendChild(btnPrev);
    nav.appendChild(btnNext);

    /* Montar card */
    card.appendChild(progressBar);
    card.appendChild(header);
    card.appendChild(conteudo);
    card.appendChild(contador);
    card.appendChild(nav);
    overlay.appendChild(card);

    /* Animações CSS */
    if (!document.getElementById('fp-dica-style')) {
      var style = document.createElement('style');
      style.id = 'fp-dica-style';
      style.textContent = [
        '@keyframes fpDicaFadeIn{from{opacity:0}to{opacity:1}}',
        '@keyframes fpDicaSlideUp{from{transform:translateY(40px);opacity:0}to{transform:none;opacity:1}}',
        '@keyframes fpDicaFadeOut{from{opacity:1}to{opacity:0}}',
        '#fp-dica-overlay button:hover{filter:brightness(.93);}'
      ].join('');
      document.head.appendChild(style);
    }

    document.body.appendChild(overlay);

    /* ------ Funções de navegação ------ */
    function _atualizarStep(idx) {
      atual = idx;

      /* Fade no conteúdo */
      conteudo.style.opacity = '0';
      setTimeout(function () {
        conteudo.innerHTML = passos[idx] || '';
        conteudo.style.opacity = '1';
      }, 120);

      contador.textContent = (idx + 1) + ' de ' + total;

      /* Atualizar barra de progresso */
      progressBar.querySelectorAll('.fp-dica-seg').forEach(function (seg) {
        var i = parseInt(seg.dataset.idx, 10);
        seg.style.background = i <= idx
          ? 'var(--brand,#FF385C)'
          : 'var(--border,#e5e7eb)';
      });

      /* Botão anterior */
      btnPrev.style.display = idx > 0 ? 'block' : 'none';

      /* Botão próximo */
      if (idx >= total - 1) {
        btnNext.textContent = 'Entendido! ✓';
        btnNext.style.background = 'var(--receita,#00A699)';
      } else {
        btnNext.textContent = 'Próxima dica →';
        btnNext.style.background = 'var(--brand,#FF385C)';
      }
    }

    function _fechar() {
      _marcarVisto(pageKey);
      overlay.style.animation = 'fpDicaFadeOut .25s ease forwards';
      setTimeout(function () {
        if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      }, 260);
    }

    btnNext.addEventListener('click', function () {
      if (atual < total - 1) {
        _atualizarStep(atual + 1);
      } else {
        _fechar();
      }
    });

    btnPrev.addEventListener('click', function () {
      if (atual > 0) _atualizarStep(atual - 1);
    });

    btnFechar.addEventListener('click', _fechar);

    /* Fechar ao clicar no overlay (fora do card) */
    overlay.addEventListener('click', function (e) {
      if (e.target === overlay) _fechar();
    });
  }

  /* ------------------------------------------------------------------ */
  /*  Inicialização                                                       */
  /* ------------------------------------------------------------------ */
  function _init() {
    /* Obtém a chave da página de window.FP_PAGE_KEY ou data-page-key do body */
    var pageKey = window.FP_PAGE_KEY
      || (document.body && document.body.getAttribute('data-page-key'))
      || null;

    if (!pageKey) return;

    var dica = DICAS[pageKey];
    if (!dica) return;

    /* Aguarda o DOM estar pronto com pequeno delay para não interferir no carregamento */
    setTimeout(function () {
      _exibirDica(pageKey, dica);
    }, 900);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _init);
  } else {
    _init();
  }

  /* Expõe API pública para uso externo (ex: botão "Ver dica novamente") */
  window.FP_Dicas = {
    /**
     * Força a exibição de uma dica (mesmo que já tenha sido vista).
     * @param {string} pageKey
     */
    mostrar: function (pageKey) {
      var dica = DICAS[pageKey];
      if (!dica) return;
      /* Reseta o flag para forçar exibição */
      try {
        localStorage.removeItem(
          (document.body && document.body.getAttribute('data-user-id') ? 'fp_dica_u' + document.body.getAttribute('data-user-id') + '_' : 'fp_dica_u0_') + pageKey
        );
      } catch (e) {}
      _exibirDica(pageKey, dica);
    },
    /** Lista todas as chaves de dicas disponíveis */
    listar: function () { return Object.keys(DICAS); },
    /** Reseta todas as dicas (útil para testes) */
    resetar: function () {
      try {
        var prefix = _userPrefix();
        Object.keys(localStorage).forEach(function (k) {
          if (k.indexOf(prefix) === 0) localStorage.removeItem(k);
        });
      } catch (e) {}
    }
  };

})();
