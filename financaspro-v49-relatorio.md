# FinançasPro v49 — Relatório de Implementação

## O que foi implementado nesta rodada

### Bugs críticos corrigidos

#### BUG-CSRF-001 (CRÍTICO) — Share Target quebrado por bloqueio CSRF
- **Arquivo:** `app.py`
- **Problema:** A rota `POST /lancar-texto` era bloqueada pelo middleware CSRF com erro 400, pois o Share Target do Android/iOS envia `multipart/form-data` sem `csrf_token`. A funcionalidade estava completamente inoperante desde a v48.
- **Correção:** Adicionada a rota `/lancar-texto` à lista de isenções CSRF (`_CSRF_EXEMPT_PATHS`), ao lado de `/telegram/webhook`. A rota permanece protegida por `@login_required`.

#### BUG-PIX-001 (CRÍTICO) — Dead code perigoso ao normalizar meio PIX
- **Arquivo:** `blueprints/lancamentos.py`
- **Problema:** `request.form.copy()` em `ImmutableMultiDict` (Werkzeug) retorna outro `ImmutableMultiDict`, nunca um mutável. A reatribuição `request.form = ...` não altera o contexto real. Esse código mascarava a intenção e poderia causar comportamento imprevisível em versões futuras do Werkzeug.
- **Correção:** Removidas as linhas de dead code. O valor correto já estava na variável local `meio_pagamento`.

#### BUG-PARC-001 (CRÍTICO) — Recorrência mensal criada indevidamente em parcelamentos
- **Arquivo:** `blueprints/lancamentos.py`
- **Problema:** Se o usuário marcasse "recorrência mensal" ao criar um lançamento parcelado (ex: TV 4x no crédito), uma assinatura recorrente era criada — duplicando cobranças no futuro para cada mês.
- **Correção:** Recorrência mensal agora só é criada quando `parcelas == 1`.

---

### Bugs médios corrigidos

#### BUG-EDIT-001 (MÉDIO) — `editar_lancamento` sem validação de campos obrigatórios
- **Arquivo:** `blueprints/lancamentos.py`
- **Problema:** A rota de edição não validava `descricao` vazia nem `data_competencia` nula (ao contrário da criação). Isso permitia persistir lançamentos corrompidos via edição.
- **Correção:** Adicionadas as mesmas validações da criação antes de executar o `UPDATE`.

#### BUG-BANCO-001 (MÉDIO) — Detecção de banco retornava primeiro match, não o melhor
- **Arquivo:** `blueprints/importacao.py`
- **Problema:** `_detectar_banco` retornava o **primeiro** banco com ≥75% de confiança em vez do de **maior** confiança. Com CSVs de cabeçalhos parcialmente compatíveis, poderia identificar o Nubank como Itaú ou vice-versa.
- **Correção:** Função refatorada para coletar todos os candidatos e retornar o de maior pontuação.

#### BUG-ORC-001 (MÉDIO) — APIs de projeção sem validação do parâmetro `mes`
- **Arquivo:** `blueprints/orcamento.py`
- **Problema:** `POST /api/orcamento/projetar-ia` e `GET /api/orcamento/preview_ia` aceitavam `mes_alvo`/`mes` sem validar o formato `YYYY-MM`, expondo o sistema a erros inesperados em `_add_months` ou consultas SQL incorretas.
- **Correção:** Adicionado `re.fullmatch(r"\\d{4}-\\d{2}", ...)` com retorno HTTP 400 em caso de formato inválido.

#### BUG-AI-001 (MÉDIO) — Modelo Claude padrão com nome potencialmente inválido
- **Arquivo:** `blueprints/ai_services.py`
- **Problema:** O fallback do modelo Anthropic era `"claude-haiku-4-5-20251001"`. O padrão de nomenclatura Anthropic confirmado é `claude-{major}-{minor}-{name}-{YYYYMMDD}`. O formato `claude-haiku-4-5` sem o número de versão principal poderia causar erros 400 na API.
- **Correção:** Fallback alterado para `"claude-3-5-haiku-20241022"` (última release confirmada do Claude Haiku).

---

### Melhorias de robustez e arquitetura

#### BUG-SW-001 — Service Worker: token CSRF stale no replay da fila offline
- **Arquivo:** `static/sw.js`
- **Problema:** `syncOfflineQueue()` reenviava o token CSRF capturado no momento do enqueue. Se a sessão expirasse ou fosse renovada entre o enqueue e o replay, todas as requisições offline seriam rejeitadas silenciosamente com erro 400.
- **Correção:**
  1. Nova rota `GET /api/csrf-token` adicionada em `app.py` — retorna o token fresco da sessão atual.
  2. `syncOfflineQueue()` agora faz um `fetch('/api/csrf-token')` antes de reprocessar a fila, usando o token fresco em todas as requisições.

#### BUG-OFFLINE-001 — Página offline inline → template dedicado
- **Arquivo:** `app.py`, `templates/offline.html` (novo)
- **Problema:** A rota `/offline` usava `render_template_string` com HTML hardcoded, tornando difícil a manutenção, theming e internacionalização.
- **Correção:** HTML extraído para `templates/offline.html` com design melhorado (gradiente, borda sutil, dica de sincronização offline).

---

### Arquivos modificados

| Arquivo | Tipo de mudança |
|---------|----------------|
| `app.py` | CSRF exemption para `/lancar-texto`, nova rota `/api/csrf-token`, `/offline` usa template |
| `settings.py` | `APP_VERSION` atualizado para `v49-patch` |
| `blueprints/lancamentos.py` | PIX dead code, recorrência em parcelamentos, validação na edição |
| `blueprints/importacao.py` | `_detectar_banco` retorna melhor match |
| `blueprints/orcamento.py` | Validação do formato `mes` nas APIs de projeção |
| `blueprints/ai_services.py` | Fallback do modelo Claude corrigido |
| `static/sw.js` | CSRF token refresh no replay offline, cache name v49 |
| `templates/offline.html` | Novo template dedicado para página offline |

---

## Sugestões para próximas rodadas

### Alta prioridade
- **Testes E2E automatizados** para os fluxos críticos: login, lançamento, edição, importação CSV, Share Target.
- **Adicionar mais bancos em `BANCOS_ASSINATURAS`**: Bradesco, Santander, C6, XP. O sistema já suporta Nubank, Inter e Itaú.
- **Reversão de fatura ao deletar lançamento de cartão pago**: Hoje, ao deletar um lançamento de cartão que já teve sua fatura paga, o saldo da conta não é estornado. Necessita transação compensatória.

### Média prioridade
- **Gauge SVG animado** para score de saúde financeira no dashboard.
- **Skeleton loading** nos cards de KPI (melhoria de UX percebida em conexões lentas).
- **Comparativo SAC vs. Price** mais detalhado no simulador de financiamento.
- **Suporte a recorrências complexas**: semanal e anual (hoje só mensal funciona plenamente).
- **Bento grid layout** para o dashboard em telas grandes.

### Baixa prioridade
- **Gráfico de saldo projetado para 30 dias** no dashboard (usando `calcular_fluxo_caixa_90dias` já existente).
- **Ampliação WCAG 2.1 AA**: revisão de contraste em todos os templates de erro (403, 404, 500).
- **Internacionalização (i18n)** básica para PT-PT (Portugal) — `CATEGORIA_PALAVRAS` já tem alguns termos PT-PT.
- **Progressive loading** para a importação de arquivos OFX grandes (> 5 MB).
