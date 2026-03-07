/**
 * FinançasPro — Sistema de Dicas de Primeiro Acesso
 * Versão: v46 | Inteligente e Adaptável ao Tema
 *
 * Exibe pop-ups de orientação na primeira vez que o usuário
 * acessa cada seção do sistema. 
 */

(function () {
  'use strict';

  /* ------------------------------------------------------------------ */
  /* Catálogo de dicas por page_key                                    */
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
        '💵 Clique em <b>+ Novo</b> para registrar receitas ou despesas.',
        '🔍 Use a barra de busca e os filtros para localizar lançamentos antigos.',
        '✏️ Clique no lápis em qualquer lançamento para o editar ou apagar.',
        '🔁 Marque como <b>Assinatura</b> em "Novo" para repetir automaticamente todo mês.',
        '📌 Lançamentos <b>pendentes</b> aparecem mais transparentes — confirme quando pagar.'
      ]
    },

    lancar_texto: {
      titulo: '🤖 Lançamento por Inteligência Artificial',
      passos: [
        '💬 Digite em texto livre, ex.: <i>"Paguei 45 reais de almoço hoje no débito"</i>.',
        '🧠 O Oráculo identifica valor, categoria, data e forma de pagamento.',
        '✅ Revise os campos detetados no "Shadow Form" antes de salvar.',
        '⚡ Ideal para registrar gastos rapidamente sem ter de preencher combos.'
      ]
    },

    conta_cartao_config: {
      titulo: '🏦 Contas e Cartões',
      passos: [
        '➕ Cadastre suas contas bancárias e cartões de crédito aqui primeiro.',
        '💳 Para cartões de crédito, defina o <b>limite</b> e os <b>dias de vencimento</b>.',
        '📊 O saldo exibido é calculado matematicamente pela soma dos seus lançamentos.',
        '✏️ O botão de edição permite ajustar o saldo base se o sistema se desalinhar da realidade.'
      ]
    },

    faturas: {
      titulo: '💳 Gestão de Faturas',
      passos: [
        '📅 As faturas são agrupadas e somadas pelo seu ciclo de cartão.',
        '✅ Clique em <b>Pagar Fatura</b> para liquidar a dívida e abater na sua conta à ordem.',
        '⚠️ Lançamentos num cartão sem fatura paga aparecem como <b>Pendentes</b> nos relatórios.',
        '💡 A barra colorida mostra o seu nível de risco de endividamento (acima de 85% fica vermelho).'
      ]
    },

    orcamento: {
      titulo: '📊 Controle de Orçamento',
      passos: [
        '🎯 Defina um limite mensal de gastos para cada categoria da sua vida.',
        '📉 A barra colorida principal mostra quanto do orçamento global já foi consumido.',
        '🤖 Use o botão <b>Prever com IA</b> para o sistema preencher o teto ideal baseado nos últimos 3 meses.',
        '📋 As Subcategorias permitem uma micro-gestão cirúrgica de cada área.'
      ]
    },

    metas: {
      titulo: '🎯 Metas Financeiras',
      passos: [
        '💡 Crie metas como <b>"Fundo de Emergência"</b> ou <b>"Carro Novo"</b>.',
        '💰 Defina o valor alvo e a data de conclusão para acompanhar a viagem.',
        '➕ Clique em <b>Registrar Aporte</b> na meta para guardar dinheiro lá.',
        '🤖 Use o <b>Aporte Automático</b> para o robô debitar um valor fixo no dia 1 de cada mês.'
      ]
    },

    envelopes: {
      titulo: '✉️ Carteiras Virtuais (Envelopes)',
      passos: [
        '💡 Envelopes são cofres virtuais para separar dinheiro vivo por finalidade.',
        '🏷️ Crie carteiras para <b>Obras</b>, <b>Férias</b>, ou <b>Impostos</b>.',
        '💵 Aloque fundos no botão "Mover Fundo" quando receber o seu salário.',
        '⚡ A tabela inferior mostra despesas não protegidas para que possa vinculá-las.'
      ]
    },

    acertos: {
      titulo: '🤝 Divisão de Despesas',
      passos: [
        '👥 Acabe com o papel e caneta nas contas de restaurante com os amigos.',
        '➕ Adicione Membros. (Marque um deles como <b>"Eu"</b> para que a sua parte vá para o Orçamento).',
        '📊 Crie uma Despesa e o sistema calcula a matemática de quem deve a quem.',
        '✅ Marque a divisão de cada amigo como "Paga" à medida que for recebendo o dinheiro.'
      ]
    },

    relatorio_mes: {
      titulo: '📈 Relatório Mensal',
      passos: [
        '📅 Use a caixa no topo para recuar a meses anteriores.',
        '🥧 O Gráfico de Pizza revela onde gastou a maior fatia do seu dinheiro.',
        '📊 O Gráfico de Barras mostra a tendência dos últimos 6 meses para contexto.',
        '📤 Descarregue tudo em PDF para o seu contabilista num só clique.'
      ]
    },

    relatorio_anual: {
      titulo: '📅 Balanço Anual',
      passos: [
        '🗓️ A visão macroscópica de todo o ano de atividade financeira.',
        '🏆 O Ranking lateral mostra os Maiores Ralos Financeiros (categorias que mais consumiram).',
        '🔄 Alterne os anos na caixa do topo para comparar com o passado.'
      ]
    },

    patrimonio: {
      titulo: '🏠 Patrimônio Líquido',
      passos: [
        '📋 Liste o seu Império: Casas, Carros, Criptomoedas e Dívidas (Hipoteca).',
        '💎 O Património Líquido é a sua verdadeira Riqueza (O que Tem menos o que Deve).',
        '📈 Prima a Lupa Laranja nas ações da Bolsa para atualizar o preço online automaticamente.',
        '📸 O sistema tira uma "Foto" no dia 1 de cada mês para construir o gráfico de evolução.'
      ]
    },

    recorrentes: {
      titulo: '🔁 Assinaturas e Recorrências',
      passos: [
        '📋 Registe aqui a Netflix, Ginásio, Condomínio ou a Renda de Casa.',
        '📅 O motor do FinançasPro irá lançar esta conta no seu Extrato automaticamente todo o mês.',
        '💡 Se a conta sofrer aumentos, edite o valor aqui para que os próximos meses assumam a subida.'
      ]
    },

    assistente: {
      titulo: '🤖 Oráculo IA',
      passos: [
        '💬 Converse com o Gestor como se fosse uma pessoa real.',
        '📊 Pergunte: <i>"Fiz asneira com o orçamento de mercado este mês?"</i>.',
        '🧠 O robô consulta a Base de Dados em tempo real para o aconselhar.',
        '🛒 Use a Calculadora Fria lateral para saber se uma compra impulsiva é segura ou não.'
      ]
    },

    importar: {
      titulo: '📥 Importar Extrato (CSV/OFX)',
      passos: [
        '📂 Descarregue o Extrato em Excel do site do seu Banco.',
        '🔍 Envie-o aqui. A IA vai apagar as linhas duplicadas por si.',
        '⚙️ Se os gastos vêm sem Categoria, treine o "Motor de Regras" (botão ao lado).',
        '✅ Pode rever linha a linha antes de confirmar o registo.'
      ]
    },

    config: {
      titulo: '⚙️ Configurações Principais',
      passos: [
        '🎨 Escolha a cor principal da aplicação e a moeda do seu país.',
        '🔔 Ajuste a percentagem em que quer ser avisado sobre perigo de Orçamento.',
        '🤖 É aqui que liga o motor da Inteligência Artificial (Gemini/OpenAI).',
        '🏠 Convide o seu parceiro(a) ativando a Partilha do "Modo Casa".'
      ]
    },

    notificacoes: {
      titulo: '🔔 Caixa de Entrada',
      passos: [
        '📋 O Sistema de Avisos Central. Orçamentos estourados aparecem aqui a vermelho.',
        '✅ Clique na caixa para apagar o aviso.',
        '⚙️ Pode desativar avisos desnecessários nos Ajustes do Telegram ou Sistema.'
      ]
    },

    telegram_config: {
      titulo: '✈️ Integração Telegram',
      passos: [
        '🤖 Controle a aplicação diretamente pelo chat do Telegram.',
        '🔑 Gere a chave mestra aqui e mande-a ao Bot para sincronizar.',
        '💬 Diga "Gastei 15 de café" no Telegram e o Bot regista na aplicação web.'
      ]
    },

    auditoria: {
      titulo: '🔍 Detetive de Auditoria',
      passos: [
        '📋 Use este ecrã se sentir que o seu saldo bancário não bate certo.',
        '⚠️ O sistema procura "Lançamentos Sem Categoria" que estragam os seus relatórios.',
        '👯 A Caça aos Duplicados deteta registos clonados para os apagar.',
        '🔄 Se o saldo teimar em falhar, use o "Hard Reset" para o motor recalcular toda a matemática.'
      ]
    },

    categorias: {
      titulo: '🏷️ Gavetas e Subdivisões',
      passos: [
        '📂 As Categorias são os pilares onde cai o seu dinheiro.',
        '🔽 As Subcategorias (Micro-Gestão) permitem detalhar onde o dinheiro flui.',
        '✏️ O Botão Arquivar esconde categorias antigas sem apagar o seu histórico passado.'
      ]
    },

    transferencias: {
      titulo: '🔄 Transferências',
      passos: [
        '💸 Mova fundos da sua Conta Base para a Conta Poupança.',
        '🏦 As transferências NÃO são despesas. Não afetam os seus gráficos de perda de dinheiro.',
        '↩️ Caso se engane, o botão de "Estornar" devolve o dinheiro imediatamente à origem.'
      ]
    },

    regras: {
      titulo: '⚙️ Motor de Regras IA',
      passos: [
        '🤖 Treine a sua conta: "Sempre que a descrição tiver UBER, a categoria é Transporte".',
        '🔍 Na próxima vez que enviar um Extrato do Banco, o sistema já sabe o que fazer.',
        '↕️ Arraste as linhas para cima e para baixo. O sistema lê as regras de Cima para Baixo!'
      ]
    }

  };

  /* ------------------------------------------------------------------ */
  /* Funções principais                                                */
  /* ------------------------------------------------------------------ */

  function _userPrefix() {
    var uid = (document.body && document.body.getAttribute('data-user-id')) || '0';
    return 'fp_dica_u' + uid + '_';
  }

  function _jaViu(pageKey) {
    try { return !!localStorage.getItem(_userPrefix() + pageKey); } 
    catch (e) { return true; }
  }

  function _marcarVisto(pageKey) {
    try { localStorage.setItem(_userPrefix() + pageKey, '1'); } catch (e) {}
  }

  function _exibirDica(pageKey, dica) {
    if (_jaViu(pageKey)) return;

    var passos = dica.passos || [];
    var total = passos.length;
    var atual = 0;

    /* Container Overlay Escuro (Glassmorphism) */
    var overlay = document.createElement('div');
    overlay.id = 'fp-dica-overlay';
    overlay.style.cssText = [
      'position:fixed', 'inset:0', 'z-index:10500',
      'background:rgba(0,0,0,.45)',
      'backdrop-filter:blur(4px)', '-webkit-backdrop-filter:blur(4px)',
      'display:flex', 'align-items:flex-end', 'justify-content:center',
      'padding:0 12px 24px', 'animation:fpDicaFadeIn .3s ease'
    ].join(';');

    /* Card Box Moderno */
    var card = document.createElement('div');
    card.style.cssText = [
      'background:var(--surface)', 'color:var(--text-1)',
      'border:1px solid var(--border)', 'border-radius:var(--r-xl, 24px)',
      'padding:24px 24px 20px', 'width:100%', 'max-width:440px',
      'box-shadow:var(--shadow-xl, 0 20px 25px rgba(0,0,0,.1))',
      'animation:fpDicaSlideUp .35s cubic-bezier(.22,.68,0,1.2)',
      'position:relative', 'font-family:inherit'
    ].join(';');

    /* Barra Progresso */
    var progressBar = document.createElement('div');
    progressBar.style.cssText = 'display:flex;gap:4px;margin-bottom:16px;';
    for (var i = 0; i < total; i++) {
      var seg = document.createElement('div');
      seg.className = 'fp-dica-seg';
      seg.dataset.idx = i;
      seg.style.cssText = [
        'flex:1', 'height:3px', 'border-radius:2px',
        'background:' + (i === 0 ? 'var(--brand)' : 'var(--surface-3)'),
        'transition:background .3s'
      ].join(';');
      progressBar.appendChild(seg);
    }

    var header = document.createElement('div');
    header.style.cssText = 'display:flex;align-items:center;justify-content:space-between;margin-bottom:12px;';

    var titulo = document.createElement('h6');
    titulo.style.cssText = 'margin:0;font-weight:800;font-size:1.05rem;color:var(--text-1);';
    titulo.innerHTML = dica.titulo;

    var btnFechar = document.createElement('button');
    btnFechar.style.cssText = [
      'background:var(--surface-3)', 'border:none', 'border-radius:50%',
      'width:32px', 'height:32px', 'cursor:pointer',
      'display:flex', 'align-items:center', 'justify-content:center',
      'color:var(--text-2)', 'font-size:1rem', 'flex-shrink:0'
    ].join(';');
    btnFechar.innerHTML = '<i class="bi bi-x-lg" style="font-size:0.8rem;font-weight:900;"></i>';

    header.appendChild(titulo);
    header.appendChild(btnFechar);

    var conteudo = document.createElement('div');
    conteudo.style.cssText = [
      'font-size:.9rem', 'line-height:1.55', 'color:var(--text-2)',
      'min-height:48px', 'margin-bottom:18px', 'transition:opacity .2s'
    ].join(';');
    conteudo.innerHTML = passos[0] || '';

    var contador = document.createElement('div');
    contador.style.cssText = 'font-size:.75rem;color:var(--text-3);font-weight:700;margin-bottom:14px;';
    contador.textContent = 'Passo 1 de ' + total;

    var nav = document.createElement('div');
    nav.style.cssText = 'display:flex;gap:10px;align-items:center;';

    var btnPrev = document.createElement('button');
    btnPrev.style.cssText = [
      'flex:0 0 auto', 'padding:10px 18px', 'border-radius:var(--r-md)',
      'border:1.5px solid var(--border)', 'background:transparent',
      'color:var(--text-2)', 'font-size:.85rem', 'font-weight:700',
      'cursor:pointer', 'display:none', 'transition:background .2s'
    ].join(';');
    btnPrev.textContent = '← Voltar';
    btnPrev.onmouseover = () => btnPrev.style.background = 'var(--surface-2)';
    btnPrev.onmouseout = () => btnPrev.style.background = 'transparent';

    var btnNext = document.createElement('button');
    btnNext.style.cssText = [
      'flex:1', 'padding:11px', 'border-radius:var(--r-md)', 'border:none',
      'background:var(--brand)', 'color:#fff', 'font-size:.875rem',
      'font-weight:800', 'cursor:pointer', 'transition:filter .2s, transform .1s'
    ].join(';');
    btnNext.textContent = total > 1 ? 'Continuar Leitura →' : 'Entendido! ✓';
    btnNext.onmouseover = () => btnNext.style.filter = 'brightness(1.1)';
    btnNext.onmouseout = () => btnNext.style.filter = 'brightness(1)';
    btnNext.onmousedown = () => btnNext.style.transform = 'scale(0.98)';
    btnNext.onmouseup = () => btnNext.style.transform = 'scale(1)';

    nav.appendChild(btnPrev);
    nav.appendChild(btnNext);

    card.appendChild(progressBar);
    card.appendChild(header);
    card.appendChild(conteudo);
    card.appendChild(contador);
    card.appendChild(nav);
    overlay.appendChild(card);

    if (!document.getElementById('fp-dica-style')) {
      var style = document.createElement('style');
      style.id = 'fp-dica-style';
      style.textContent = [
        '@keyframes fpDicaFadeIn{from{opacity:0}to{opacity:1}}',
        '@keyframes fpDicaSlideUp{from{transform:translateY(40px);opacity:0}to{transform:none;opacity:1}}',
        '@keyframes fpDicaFadeOut{from{opacity:1}to{opacity:0}}'
      ].join('');
      document.head.appendChild(style);
    }

    document.body.appendChild(overlay);

    function _atualizarStep(idx) {
      atual = idx;
      conteudo.style.opacity = '0';
      setTimeout(function () {
        conteudo.innerHTML = passos[idx] || '';
        conteudo.style.opacity = '1';
      }, 120);

      contador.textContent = 'Passo ' + (idx + 1) + ' de ' + total;

      progressBar.querySelectorAll('.fp-dica-seg').forEach(function (seg) {
        var i = parseInt(seg.dataset.idx, 10);
        seg.style.background = i <= idx ? 'var(--brand)' : 'var(--surface-3)';
      });

      btnPrev.style.display = idx > 0 ? 'block' : 'none';

      if (idx >= total - 1) {
        btnNext.textContent = 'Começar a Usar ✓';
        btnNext.style.background = 'var(--receita)';
      } else {
        btnNext.textContent = 'Continuar Leitura →';
        btnNext.style.background = 'var(--brand)';
      }
    }

    function _fechar() {
      _marcarVisto(pageKey);
      overlay.style.animation = 'fpDicaFadeOut .25s ease forwards';
      setTimeout(function () { if (overlay.parentNode) overlay.parentNode.removeChild(overlay); }, 260);
    }

    btnNext.addEventListener('click', function () {
      if (atual < total - 1) _atualizarStep(atual + 1); else _fechar();
    });
    btnPrev.addEventListener('click', function () { if (atual > 0) _atualizarStep(atual - 1); });
    btnFechar.addEventListener('click', _fechar);
    overlay.addEventListener('click', function (e) { if (e.target === overlay) _fechar(); });
  }

  function _init() {
    var pageKey = window.FP_PAGE_KEY || (document.body && document.body.getAttribute('data-page-key')) || null;
    if (!pageKey) return;
    var dica = DICAS[pageKey];
    if (!dica) return;
    setTimeout(function () { _exibirDica(pageKey, dica); }, 1000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _init);
  else _init();

  window.FP_Dicas = {
    mostrar: function (pageKey) {
      var dica = DICAS[pageKey];
      if (!dica) return;
      try { localStorage.removeItem((document.body && document.body.getAttribute('data-user-id') ? 'fp_dica_u' + document.body.getAttribute('data-user-id') + '_' : 'fp_dica_u0_') + pageKey); } catch (e) {}
      _exibirDica(pageKey, dica);
    },
    listar: function () { return Object.keys(DICAS); },
    resetar: function () {
      try {
        var prefix = _userPrefix();
        Object.keys(localStorage).forEach(function (k) { if (k.indexOf(prefix) === 0) localStorage.removeItem(k); });
      } catch (e) {}
    }
  };

})();