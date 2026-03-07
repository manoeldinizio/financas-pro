# FinançasPro — Log de Versões

## v43 — UX, Segurança, Tema, PWA e Correções (06/03/2026)

### TEMA-001 — Cor de tema não estava sendo aplicada
**Arquivos:** `app.py`, `templates/base.html`
- **Bug:** `tema_cor` era salvo no banco mas nunca injetado no CSS. O `:root` hardcodeava `--brand:#FF385C` sem ler o valor do usuário.
- **Correção:** Novo `@app.context_processor` `inject_tema_cor()` em `app.py` — lê `configuracoes.tema_cor` do usuário autenticado e expõe `brand_color`, `brand_dk_color`, `brand_lt_color`, `brand_border_color` como variáveis Jinja.
- `base.html`: `:root` agora usa `{{ brand_color|default('#FF385C') }}` etc. para os valores dinâmicos.
- Suporte completo a 3 temas: `coral` (#FF385C), `azul` (#2563EB), `verde` (#00A699).

---

### LOGIN-001 — Textos da tela de login revisados
**Arquivo:** `templates/login.html`, `templates/registrar.html`
- Heading login: "Bem-vindo de volta 👋" com emoji amigável
- Subtítulo: "Entre na sua conta para gerenciar suas finanças" (mais claro sobre o propósito)
- Heading registro: "Crie sua conta gratuita"
- Subtítulo registro: "Controle financeiro completo, direto no seu bolso"

---

### SENHA-001 — Critérios de senha exibidos na criação de conta
**Arquivo:** `templates/registrar.html`
- Substituído texto genérico "Mínimo 8 caracteres, 1 maiúscula e 1 número" por checklist visual com 5 requisitos:
  - ✅ Mínimo de 8 caracteres
  - ✅ Pelo menos 1 letra maiúscula (A-Z)
  - ✅ Pelo menos 1 letra minúscula (a-z)
  - ✅ Pelo menos 1 número (0-9)
  - ✅ Pelo menos 1 caractere especial (!@#$%...)
- Validação em tempo real: ícones mudam de ⚪ para ✅ verde conforme o usuário digita (listener `input` sem dependências).

---

### ACESSO-001 — Perfil de usuário comum com configurações exclusivas de admin
**Arquivo:** `templates/config.html`
- **Bug:** Seção "Assistente (IA)" exibia seletor de Provedor e campo de Modelo para todos os usuários. Essas configurações de infraestrutura são exclusivas do admin.
- **Correção:** Campos `ai_provider` e `ai_model` (e dica de API key) envolvidos em `{% if current_user.is_admin %}`. Usuários comuns veem apenas o seletor de Escopo de dados.
- Badge visual "Admin" nos labels protegidos para transparência.

---

### CASA-001 — Confirmação ao sair da Casa
**Arquivo:** `templates/config.html`
- Botão "Sair da Casa" agora exige confirmação JavaScript (`confirm()`) antes de submeter o formulário, prevenindo saída acidental da casa compartilhada.
- Mensagem: "Tem certeza que deseja sair da Casa? Você perderá o acesso à visão compartilhada."

---

### LANCAMENTOS-001 — Card de lançamento rápido removido da lista
**Arquivo:** `templates/lancamentos.html`
- **Bug:** Card "Lançamento por texto" (✍️) aparecia na tela de listagem `/lancamentos`, onde não deveria ter ações de lançar.
- **Correção:** Card envolvido em `{% if only_form %}` — aparece apenas na rota `/lancar` (formulário dedicado).

---

### PWA-001 — Botão de instalação do app (como no controle de frequência)
**Arquivos:** `templates/login.html`, `templates/base.html`, `static/manifest.json`
- Listener `beforeinstallprompt` adicionado na tela de login E no app (base.html).
- Banner de instalação exibido automaticamente no primeiro acesso elegível (Android/Chrome).
- Banner inclui ícone, nome, descrição e botão "Instalar" que chama `deferredPrompt.prompt()`.
- Não reaparece se o usuário dispensar na sessão (`sessionStorage`).
- `manifest.json`: adicionado `display_override: ['standalone', 'minimal-ui']` e shortcuts adicionais (Telegram Bot, Assistente IA).

---

### TG-MOBILE-001 — Atalho Telegram não funcionando no PWA mobile
**Arquivo:** `templates/telegram_config.html`
- **Bug:** Link `<a target="_blank">` para `t.me/` não abre o Telegram em modo PWA standalone no iOS — o contexto standalone bloqueia navegação externa pelo atributo `target`.
- **Correção:** Adicionado `onclick="window.open(this.href,'_blank','noopener,noreferrer');return false;"` — força abertura via `window.open()` que funciona em standalone iOS e Android.

---

### IA-429-001 — Erro 429 exibe mensagem amigável ao usuário
**Arquivo:** `templates/assistente.html`
- **Bug:** Quando a API de IA retornava HTTP 429 (rate limit), o usuário via apenas "Erro ao responder." genérico.
- **Correção:** Detecção de `resp.status === 429` exibe mensagem específica: "⏳ Limite de requisições atingido na API de IA. Aguarde alguns segundos e tente novamente, ou mude para o provedor 'Local (heurístico)' nas configurações."

---

### Melhorias do Controle de Frequência aplicadas ao FinançasPro
Analisado o projeto `controle-frequencia-v2`. Melhorias já presentes/aplicadas:
- `manifest.json` com `display_override`: aplicado (PWA-001)
- `beforeinstallprompt` para instalação nativa: aplicado (PWA-001)
- Roles/permissões por tipo de usuário: aplicado parcialmente (ACESSO-001, perfil admin vs comum)
- Proteção de rotas com redirect para login: já existia no FinançasPro via `@login_required`

---

### Backlog v43 (próximas prioridades — não aplicadas neste patch)
- **PERF-001:** Cache do dashboard com `flask_caching` (60s) — estava no backlog v42
- **PERF-002:** Paginação em lançamentos (LIMIT 50 OFFSET) — estava no backlog v42
- **ICONS-001:** Regenerar ícones PWA com fundo sólido sem halo/borda preta — requer ferramenta de imagem
- **SEC-009:** Rate limiting por email no registro (além de IP) — estava no backlog v42
- **ARQ-001:** Circular imports → blueprints/utils.py

---



## v42 — IA Avançada + Telegram Completo (06/03/2026)

Aplicação de todas as 17 melhorias identificadas na análise técnica dos módulos `ai_services.py`, `assistente.py` e `telegram_bot.py`.

### IA-001 — Histórico de conversa multi-turn
**Arquivos:** `ai_services.py`, `assistente.py`
- `gerar_resposta_assistente()` aceita novo parâmetro `historico: List[Dict]`
- `/api/assistente` recebe `historico` do frontend e repassa ao LLM
- OpenAI e Claude agora recebem últimas 10 trocas como `messages[]` na chamada
- Permite perguntas de acompanhamento: "e o mês passado?", "e na categoria Alimentação?"

### IA-002 — Detecção de intenção via LLM
**Arquivo:** `ai_services.py` — nova função `_detectar_intencao_llm()`
- Quando LLM está habilitado, a intenção é classificada pelo próprio modelo via JSON mode (OpenAI `response_format: json_object`, Claude e Gemini via prompt)
- Suporta variações do português que o regex falha: "gastei cinquenta reais", "cem conto de farmácia"
- Regex (`_detectar_intencao`) mantido como fallback se LLM indisponível

### IA-003 — Novas ações agênticas
**Arquivo:** `ai_services.py`
- `editar_lancamento`: altera valor de lançamento buscando por descrição aproximada
- `excluir_lancamento`: exclusão com confirmação obrigatória (retorna `requer_confirmacao: True`, executa só após segunda chamada)
- `confirmar_exclusao`: executa exclusão após confirmação explícita do usuário
- `criar_recorrente`: cria lançamento com flag `recorrente=1` e `periodicidade` mensal/semanal/anual
- `marcar_pago`: efetiva pagamento pendente (`realizado='SIM'` + `data_pagamento`)
- Suporte a valores por extenso: `_VALORES_EXTENSO` dict + lógica em `_extrair_valor_reais()`
- `_SYSTEM_PROMPT_BASE` atualizado com novas ações disponíveis

### IA-004 — Últimas 10 transações sempre no snapshot
**Arquivo:** `ai_services.py` — função `build_ai_snapshot()`
- Campo `ultimas_transacoes` adicionado ao snap independente do `ai_scope`
- Usa `_visao_where` para respeitar casa compartilhada
- LLM sempre tem contexto de transações recentes sem necessidade de `ai_scope=transactions_last_30`

### IA-005 — `_resposta_local` com roteamento por tópico
**Arquivo:** `ai_services.py`
- Substituída lógica de bloco único por roteamento por regex de tópico:
  - `metas/objetivo/poupança` → seção de metas e reserva
  - `reserva/emergência` → progresso detalhado da reserva
  - `orçamento/estourou` → status do orçamento + top categorias
  - `saldo/disponível/contas` → saldo e liquidez
  - `últimas transações/recente` → lista de ultimas_transacoes
  - Padrão: resumo geral como antes
- Dica final atualizada com lista completa de ações disponíveis (v42)

### IA-006 — Streaming de resposta (SSE)
**Arquivos:** `ai_services.py`, `assistente.py`
- Novas funções: `gerar_stream_openai()` e `gerar_stream_claude()` com `stream=True`
- Novo endpoint Flask: `POST /api/assistente/stream` retorna `text/event-stream`
- Formato SSE: `data: {"chunk": "texto"}\n\n` + `data: [DONE]\n\n`
- Fallback: provedor local/gemini envia resposta em bloco único via SSE
- Header `X-Accel-Buffering: no` para compatibilidade com nginx

### IA-007 — Log de interações com a IA
**Arquivo:** `ai_services.py` — nova função `_log_interacao_ia()`
- Tabela `ai_logs` criada automaticamente (`CREATE TABLE IF NOT EXISTS`)
- Colunas: `usuario_id`, `pergunta`, `resposta`, `acao_executada`, `provider`, `ms_resposta`, `criado_em`
- Inserção assíncrona no fluxo normal de `gerar_resposta_assistente()`
- Tempo de resposta medido com `time.monotonic()`; erros de log nunca quebram o fluxo principal

---

### TG-001 — Comando `/ia` (e alias `/perguntar`)
**Arquivo:** `telegram_bot.py` — nova função `cmd_ia()`
- Chama `gerar_resposta_assistente()` com snapshot completo do usuário
- `_html_para_texto()` converte HTML do assistente para texto limpo do Telegram
- Mensagem de "digitando" exibida antes da consulta; resposta truncada em 3800 chars
- Registrado no dispatcher como `"ia"` e `"perguntar"`

### TG-002 — Texto livre inteligente (pergunta vs lançamento)
**Arquivo:** `telegram_bot.py` — nova função `_e_pergunta()`
- Detecta interrogativas, verbos de consulta e ausência de número
- Texto livre com `?` ou que começa com "quanto", "como", etc. → `cmd_ia()`
- Texto com valor numérico → `cmd_lancar()` (comportamento anterior)

### TG-003 — Confirmação inline ao lançar
**Arquivo:** `telegram_bot.py`
- `cmd_lancar()` agora exibe `InlineKeyboardMarkup` com "✅ Confirmar / ❌ Cancelar" antes de gravar
- Estado pendente guardado em `_pendentes_confirmacao: dict` (TTL implícito — dados descartados se não confirmados)
- Novo handler `_processar_callback()` processa `callback_query` do Telegram
- `processar_update()` verifica `callback_query` antes de processar `message`

### TG-004 — Comando `/extrato [N]`
**Arquivo:** `telegram_bot.py` — nova função `cmd_extrato()`
- Mostra últimas N transações (padrão 7, máximo 15) com data, descrição truncada e valor
- Adicionado ao dispatcher e ao `/ajuda`

### TG-005 — Deep link de vinculação
**Arquivo:** `telegram_bot.py`
- `api_gerar_codigo()` retorna novo campo `deep_link`: `t.me/BOT_USERNAME?start=CODIGO`
- Requer variável de ambiente `TELEGRAM_BOT_USERNAME` (ex: `meubot`)
- `cmd_start()` trata argumento do deep link: se receber código em `/start XXXX`, chama `cmd_vincular()` automaticamente
- Reduz vinculação de 4 passos para 1 clique

### TG-006 — BUG: `/resumo` e `/orcamento` ignoravam casa compartilhada
**Arquivo:** `telegram_bot.py` — função `_kpis_mes()`
- **CRITICAL BUG FIX:** `_kpis_mes()` usava `WHERE usuario_id=?` diretamente, ignorando casas compartilhadas
- Corrigido para usar `_visao_where(conn, uid)` (mesma lógica do app web)
- Afetava: `/resumo`, `/orcamento`, todos os KPIs do Telegram para usuários em casas compartilhadas

### TG-007 — `/resumo` com mês opcional
**Arquivo:** `telegram_bot.py` — função `cmd_resumo()`
- Aceita argumento: `/resumo 2026-01` (formato YYYY-MM) ou `/resumo 01` (só mês, ano atual)
- Sem argumento: continua mostrando mês atual

### TG-008 — Guard no resumo semanal
**Arquivo:** `telegram_bot.py` — função `notificar_resumo_semanal_telegram()`
- Adicionado guard `if date.today().weekday() != 0: return`
- Evita múltiplos disparos diários se o scheduler for configurado incorretamente

### TG-009 — Rate limiting por chat_id
**Arquivo:** `telegram_bot.py`
- `_rate_limit: dict` em memória — `{chat_id: [timestamps]}`
- Limite: 20 mensagens por minuto por chat
- `_verificar_rate_limit()` chamado no início de `processar_update()` — ignora silenciosamente flood

### TG-010 — Comando `/categorias`
**Arquivo:** `telegram_bot.py` — nova função `cmd_categorias()`
- Lista categorias de despesa com gasto do mês e barra de progresso (`_barra()` existente)
- Indicadores: 🔴 estourado / 🟠 ≥80% / 🟢 dentro / ⚪ sem orçamento definido
- Máximo 12 categorias ordenadas por gasto

---

### Variáveis de ambiente novas (v42)
| Variável | Uso |
|---|---|
| `TELEGRAM_BOT_USERNAME` | Deep link de vinculação (TG-005) |

### Migrações de banco de dados (v42)
| Tabela | Ação |
|---|---|
| `ai_logs` | `CREATE TABLE IF NOT EXISTS` — automático na primeira chamada |
| `lancamentos` | Colunas `recorrente` e `periodicidade` — verificar se já existem antes de aplicar |

---

## v41 — Correções de Tema e Admin (06/03/2026)

### BUG-001: Modo Claro com texto invisível
**Problema:** Dezenas de templates usavam classes Bootstrap hardcoded para tema escuro (`text-light`, `table-dark`, `bg-dark`, `border-secondary`). No modo claro, texto ficava branco sobre fundo branco.

**Arquivos afetados (18 templates):**
orcamento, regras, conta_cartao, importar_mapear, recorrentes, metas, lancamentos, importar_revisar, categorias, index, patrimonio, importar, config, admin_logs, auditoria, transferencias, telegram_config, relatorio_mes

**Correções:**
- `text-light` → `text-body` (usa `var(--text-1)` — adapta ao tema)
- `table-dark` → removido (base.html já tem estilos de tabela via CSS vars)
- `bg-dark text-light border-secondary` → `style="background:var(--surface-2);..."`
- `badge bg-dark` → `style="background:var(--surface-3);color:var(--text-1);"`
- Adicionadas classes utilitárias em base.html: `.border-theme`, `.bg-surface`, `.text-body`

---

### BUG-002: Toggle de tema não funcionando corretamente
**Problema:** Usuários com `prefers-color-scheme: dark` no SO ficavam em dark mesmo após trocar para light. O `@media (prefers-color-scheme:dark)` sobrepunha o `localStorage`.

**Correções em `base.html`:**
- Adicionado CSS override explícito `html[data-theme="light"]` com todas as variáveis de tema claro (cancela o @media)
- Script `<head>` agora seta `document.documentElement.style.colorScheme` além de `data-theme`
- Toggle também atualiza `colorScheme` na mudança
- CSS do accordion adaptado ao tema (sem forçar escuro)
- `.log-container-theme` usa CSS vars, com override dark só no `[data-theme=dark]`

---

### BUG-003: Painel Admin sem ações nos usuários
**Problema 1:** A condição `{% if u.id != current_user.id %}` escondia TODAS as ações quando o admin era o único usuário ou visualizava a si mesmo. A coluna AÇÕES mostrava apenas `—`.

**Correção em `admin.html`:**
- Botões de toggle ativo/admin ficam condicionais (`{% if u.id != current_user.id %}`), mas agora dentro do `<div>` de ações junto com o botão de revogar sessão
- Para o próprio usuário: exibe badge "🔐 Você" (disabled) + botão de revogar sessão (útil para deslogar outros dispositivos)
- Botão revogar sessão agora visível para todos os usuários

**Problema 2:** Link "Logs do Sistema" na aba usava `{{ logs_url }}` — variável não passada pelo blueprint, causando erro Jinja2.

**Correção:** Trocado para `url_for('admin.logs')` diretamente no template.

---

## v40 — Ícones PWA e Splash Screen (06/03/2026)
- Ícones regenerados do zero (sem borda preta)
- Fundo brand #FF385C, símbolo F branco, cantos arredondados
- manifest.json: background_color corrigido para #FF385C
- apple-mobile-web-app-status-bar-style: black-translucent → default

## v39 — Correções XSS nos Templates (06/03/2026)
- XSS-001: escape HTML em input do usuário no assistente.html
- XSS-002: escape em dados de lançamentos no drilldown do dashboard
- XSS-003: escape em nome_categoria no badge de sugestão
- URLs hardcoded /lancamentos e /notificacoes → url_for()

## v38 — Logging + Race Condition + CSRF + Performance (06/03/2026)
- ERRO-006: Race condition em recorrentes (INSERT OR IGNORE)
- PERF-004: Double query no dashboard eliminada
- SEC-006: CSRF bypass via JSON content-type corrigido
- LOG-001: Sistema centralizado de logs com viewer em /admin/logs

---

## v42.2 — Correção de Layout Responsivo Mobile (06/03/2026)

### LAYOUT-001 — `overflow:hidden` no `.card` quebrando grid em mobile (Safari/iOS)
**Arquivo:** `templates/base.html`
- `.card`, `.table-custom` e `.table-wrapper` usavam `overflow:hidden`, que cria um Block Formatting Context (BFC) e interfere com o reflow do grid Bootstrap em navegadores mobile, especialmente Safari iOS
- Trocado para `overflow:clip`: mantém o clipping visual do `border-radius` sem criar BFC nem afetar scroll/wrap de elementos filhos

### LAYOUT-002 — `col-md-*` sem fallback `col-12` explícito
**Arquivos:** `dashboard.html`, `lancamentos.html`, `relatorio_mes.html`, `orcamento.html`, `patrimonio.html`, `metas.html`, `relatorio_anual.html`
- 66 colunas com apenas `col-md-*` sem `col-*` base explícito
- Adicionado `col-12` como classe base em todas elas
- Bootstrap 5 implicitamente tratava como 100% abaixo de `md`, mas a ausência da classe explícita causava comportamento inconsistente quando o pai tinha BFC ativo (`overflow:hidden`)

---

## v42.1 — Hotfix CSP + Chart.js (06/03/2026)

### SEC-008 — `connect-src` bloqueando source maps do Bootstrap
**Arquivo:** `app.py`
- `connect-src` da CSP só permitia `'self'`, bloqueando a busca do `bootstrap.min.css.map` pelo navegador
- Adicionado `https://cdn.jsdelivr.net` ao `connect-src`

### FIX-001 — `Chart is not defined` no dashboard e relatório mensal
**Arquivo:** `templates/base.html`
- Chart.js carregado com `defer`, o que adiava sua execução para depois do parsing do HTML
- Scripts inline nos `{% block scripts %}` de `dashboard.html` e `relatorio_mes.html` tentavam instanciar `Chart` antes dele estar disponível
- Removido `defer` do `<script>` do Chart.js para garantir disponibilidade global antes dos blocos filhos

---

## Backlog v42 (próximas prioridades)
- PERF-001: Cache do dashboard (flask_caching, 60s)
- PERF-002: Paginação em lançamentos (LIMIT 50 OFFSET ?)
- ARQ-001: Circular imports → blueprints/utils.py
- LOG-002: Slow query log em database.py (threshold 100ms)
- SEC-007: Rate limit por email (além de IP)
## v44 — Senha, Segurança, Telegram Atalhos, Mobile, IA (06/03/2026)

### SENHA-002 — Usuário pode alterar a própria senha
**Arquivos:** `blueprints/auth.py`, `templates/alterar_senha.html`, `templates/config.html`, `templates/base.html`
- Nova rota `GET/POST /alterar-senha` com decorator `@login_required`
- Valida senha atual antes de aceitar a nova (previne troca sem autenticação)
- Usa `_validar_senha()` existente — mesmos critérios (8 chars, maiúscula, minúscula, número, especial)
- Template `alterar_senha.html` com checklist visual em tempo real (igual ao registro)
- Botão "Alterar Senha" adicionado na seção Segurança da Conta em `config.html`
- Link "Alterar Senha" adicionado no menu offcanvas mobile
- Auditoria registrada em `registrar_auditoria()` com ação `"alterar_senha"`

---

### CONFIG-001 — Bloco 2FA estava fora do {% block content %}
**Arquivo:** `templates/config.html`
- **Bug crítico:** O card de segurança (2FA) estava posicionado ANTES de `{% block content %}` no template, causando renderização fora do container principal no Jinja2.
- **Correção:** Card refatorado e movido para dentro do `{% block content %}`, agora como seção "Segurança da Conta" unificada com o botão de alterar senha.

---

### ACESSO-002 — Cadastro aberto para qualquer pessoa com o link
**Arquivo:** `settings.py`, `templates/admin.html`
- **Bug de segurança:** `REGISTRO_ABERTO` tinha default `"true"`, qualquer pessoa com a URL podia criar conta.
- **Correção:** Default alterado para `"false"` — agora é necessário definir `REGISTRO_ABERTO=true` explicitamente no ambiente para liberar cadastro sem código.
- Admin panel mostra alerta visual (amarelo) quando o cadastro está aberto sem `INVITE_CODE` definido.
- Painel admin exibe status colorido: verde (false = bloqueado) / vermelho (true = aberto).

---

### TG-CMDS-001 — Atalhos do bot Telegram não apareciam no teclado
**Arquivos:** `blueprints/telegram_bot.py`, `templates/telegram_config.html`
- **Bug:** Nunca havia chamada `setMyCommands` — o Telegram não sabia quais comandos o bot suportava, então não exibia autocomplete.
- **Correção:** Nova função `_registrar_comandos_bot()` chama `setMyCommands` com 12 comandos documentados:
  `/resumo`, `/saldo`, `/extrato`, `/categorias`, `/orcamento`, `/metas`, `/pendentes`, `/lancar`, `/ia`, `/alertas`, `/vincular`, `/ajuda`
- `registrar_webhook()` agora chama `_registrar_comandos_bot()` automaticamente após registrar o webhook.
- Nova rota `POST /telegram/registrar-comandos` permite atualizar os comandos sem reregistrar webhook.
- Botão "📋 Atualizar Atalhos do Bot" adicionado na página de configuração do Telegram.

---

### PWA-002 — Manifest com URL errada para Telegram
**Arquivo:** `static/manifest.json`
- **Bug:** Shortcut do Telegram apontava para `/telegram` (rota inexistente → 404).
- **Correção:** Corrigido para `/telegram/configurar`.
- Shortcut "Assistente IA" reposicionado antes do Telegram na ordem de prioridade.

---

### PWA-003 — Banner de instalação com erro de JavaScript
**Arquivo:** `templates/base.html`
- **Bug:** O botão fechar do banner de instalação usava `this.closest('#pwa-install-banner')` — `closest()` não aceita seletores de ID com `#` em alguns browsers; e a construção com string HTML inline causava problemas de escaping de aspas.
- **Correção:** Banner reconstruído com `document.createElement()` para todos os elementos filhos — zero problemas de escaping, funciona em todos os browsers.

---

### IA-429-002 — Erro 429 propagado como HTTP 429 ao frontend
**Arquivo:** `blueprints/assistente.py`
- **Bug:** A função `gerar_resposta_assistente()` capturava internamente o 429 e retornava texto de fallback. O endpoint `/api/assistente` sempre retornava HTTP 200, então o frontend não conseguia detectar a condição de rate-limit.
- **Correção:** Após receber a resposta, o endpoint verifica se a string contém indicadores de rate-limit ("Limite", "429", "Too Many", "quota") e retorna HTTP 429 com `{"error": ..., "rate_limited": true}`.
- Frontend (v43) já tratava `resp.status === 429` com mensagem amigável — agora funciona de verdade.

---

### Notas de deploy v44
| Variável de ambiente | Ação necessária |
|---|---|
| `REGISTRO_ABERTO` | **Revisar!** Se era omitida (padrão true), agora o padrão é false. Defina `REGISTRO_ABERTO=true` se quiser manter aberto, ou defina `INVITE_CODE=seu-codigo` para exigir convite. |


## v45 — Correção de todos os bugs auditados (06/03/2026)

### BUG-001 — SQL inválido em `top_cats` no Relatório Anual
**Arquivo:** `blueprints/relatorio_anual.py`
- A query de top categorias usava manipulação de string hacky (`where_sql.replace(...)`) para ajustar alias — podia gerar SQL inválido no modo Casa.
- **Correção:** Usa `_visao_where(conn, uid, alias="l")` corretamente, igual ao restante do sistema.

### BUG-002 — PDF Anual exibia "Sem categoria" em todas as linhas
**Arquivo:** `blueprints/relatorio_anual.py`
- A query retorna a chave `cat`, mas o código do PDF buscava `cat_nome` — nunca encontrava, sempre exibia "Sem categoria".
- **Correção:** `r.get("cat_nome")` → `r.get("cat")`.

### BUG-003 — `toast-container` sem `bottom`/`right` — cobria a tela em 0,0
**Arquivo:** `templates/base.html`
- O div `#toast-container` tinha `position:fixed` mas sem coordenadas inline, ficando no canto superior esquerdo e interceptando cliques sobre o conteúdo.
- **Correção:** Adicionado `bottom:calc(var(--botnav-h,64px) + 16px);right:16px` inline, consistente com o CSS da classe.

### BUG-004 — `is_admin` no Telegram verificava `id=1` hardcoded
**Arquivo:** `blueprints/telegram_bot.py`
- `pagina_configurar()` usava `WHERE id=1 AND id=?` para detectar admin — o segundo admin nunca enxergava as opções de configuração do bot.
- **Correção:** `is_admin = bool(current_user.is_admin)`.

### BUG-005 — `registrar_auditoria` importado inline 5× em auth.py
**Arquivo:** `blueprints/auth.py`
- `from common import registrar_auditoria` aparecia dentro de 5 funções diferentes. Além de poluição de código, causava overhead desnecessário.
- **Correção:** Movido para o topo do arquivo como import único.

### BUG-006 — SW cache travado em v26 após troca de ícones
**Arquivo:** `static/sw.js`
- `CACHE_NAME = 'financas-pro-v26-0'` nunca foi atualizado — usuários com PWA instalado continuavam servindo ícones e assets antigos.
- **Correção:** `CACHE_NAME = 'financas-pro-v45-0'`. O navegador descarta o cache antigo e baixa os assets atualizados.

### BUG-007 — `meta theme-color` hardcoded `#FF385C`
**Arquivo:** `templates/base.html`
- A barra de status do sistema (Android/iOS) sempre mostrava vermelho, ignorando o tema configurado pelo usuário (azul, verde).
- **Correção:** `content="{{ brand_color|default('#FF385C') }}"` — usa a cor do `context_processor`.

### BUG-008 — `inject_tema_cor` fazia query no banco em toda requisição
**Arquivo:** `app.py`, `blueprints/config.py`
- O `context_processor` abria conexão com o banco e executava SELECT a cada requisição, incluindo chamadas de API e assets.
- **Correção:** Cache do tema salvo em `session[f"tema_cor_{uid}"]`. Invalidado automaticamente ao salvar configurações em `config.py`.

### BUG-009 — Rotas de webhook/comandos Telegram sem proteção de admin
**Arquivo:** `blueprints/telegram_bot.py`
- `POST /telegram/registrar-webhook` e `POST /telegram/registrar-comandos` tinham apenas `@login_required` — qualquer usuário podia sobrescrever o webhook do bot.
- **Correção:** Adicionado check `if not current_user.is_admin: return 403` em ambas as rotas.

---

## v46 — Varredura profunda e correção de bugs remanescentes (06/03/2026)

### BUG-010 — `</div>` extra em `importar_revisar.html`
**Arquivo:** `templates/importar_revisar.html`
- Um `</div>` órfão após a tag `</script>` causava estrutura HTML inválida, podendo quebrar o layout da página de revisão de importações.
- **Correção:** Tag removida. Todos os 39 templates agora com divs perfeitamente balanceados.

### BUG-011 — `meta theme-color` e `msapplication-TileColor` ainda hardcoded em `#FF385C`
**Arquivo:** `templates/base.html`
- Embora a tag inicial tenha sido corrigida na v45, o JS do toggle dark mode ainda sobrescrevia as metas com `#FF385C` fixo ao trocar de tema. A tag `msapplication-TileColor` (Windows/Edge) também era hardcoded.
- **Correção:** JS lê `--brand` do CSS custom property via `getComputedStyle()` para usar sempre a cor do tema ativo. `msapplication-TileColor` passou a usar `{{ brand_color }}`.

