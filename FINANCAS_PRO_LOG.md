# FinançasPro — Log de Versões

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
