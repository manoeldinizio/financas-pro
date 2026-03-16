# FinançasPro — Log de Versões e Arquitetura

## v48 — Patch Técnico de Bugs, Segurança e UX
**Data:** Março de 2026

### Entregas principais
- APP_VERSION sincronizada para `v48-patch`.
- Correções de CSRF nas chamadas AJAX críticas.
- Orçamento com IA restaurado com novos endpoints de projeção e aplicação.
- PWA com `share_target`, badge e fila offline para lançamentos.
- FAB mobile de lançamento rápido.
- Importação CSV com detecção automática de banco.
- Ajustes de acessibilidade em toasts, modais e gráficos.

---

## v47 — The Great Refactoring: Fase 1 (Backend) & Fase 2 (Frontend)
**Data:** Março de 2026
**Arquiteto:** IA & Humano (Sessão de Refatoração Massiva)

A maior atualização da história do projeto. O sistema deixou de ser um script monolítico e transformou-se numa aplicação web progressiva (PWA) de nível bancário, com segurança reforçada e injeção profunda de IA.

### 🛡️ 1. Segurança & Estabilidade (Nível Bancário)
- **Bloqueio de Duplo Clique:** Injeção da classe global `form-loading` em todos os formulários. O JS agora interceta o submit, desativa o botão e mostra um spinner, prevenindo pagamentos duplos por falhas de rede.
- **Proteção CSRF Universal:** Tokens CSRF adicionados a *todos* os formulários e chamadas `fetch` (AJAX).
- **Proteção contra BOLA:** Validação estrita nos endpoints de Envelopes e Split para garantir que um utilizador não manipula IDs de lançamentos de terceiros.
- **Rate Limiting (Anti-DDoS):** Adicionado `429.html` e limites de rota.
- **2FA Magia UX:** O formulário de verificação 2FA agora faz *auto-submit* instantâneo assim que o 6º dígito é introduzido.
- **Mascaramento de Logs:** O `app_logger.py` agora censura passwords e tokens nas URLs guardadas.

### 🧠 2. Inteligência Artificial & Automação
- **Motor Jaccard de Categorização:** Algoritmo que lê o histórico do utilizador e prevê categorias para novos gastos com percentagem de confiança.
- **Extrator NLP / Telegram Stateless:** O bot do Telegram (`telegram_bot.py`) e a rota `/lancar` interpretam texto livre ("Gastei 40 no mercado"). O bot agora guarda o estado na BD (`telegram_pendentes`) em vez da RAM, permitindo multi-workers (Gunicorn).
- **OCR com IA:** Leitura de recibos e faturas por imagem agora prevê automaticamente a categoria.
- **Oráculo "Cabe no Bolso":** Simulador preditivo que cruza compras impulsivas com o orçamento mensal e a saúde financeira.
- **Auto-Vacuum:** O `backup_scheduler.py` roda rotinas de desfragmentação da base de dados de madrugada.

### ⚙️ 3. Mecânicas Financeiras Avançadas
- **Splitwise Integrado:** Divisão de despesas. Adicionada a opção "Sou Eu", que sincroniza automaticamente a quota-parte do utilizador para o seu Orçamento e Lançamentos.
- **Envelopes (Virtual Wallets):** Separação de dinheiro em cofres. O sistema sugere "Lançamentos Órfãos" para vincular aos envelopes.
- **Barra de Tensão de Crédito:** Os cartões de crédito agora mostram barras de progresso que ficam vermelhas se o uso passar dos 85% do limite.
- **Subcategorias & Orçamento Preditivo:** O orçamento agora tem micro-gestão. A IA pode preencher o orçamento do mês com base na média ponderada dos últimos 3 meses.

### 🎨 4. Frontend UI/UX (Glassmorphism & Tema Dinâmico)
- **Base.html DRY:** Código repetido eliminado. As páginas herdam um layout mestre.
- **Cores Dinâmicas no Chart.js:** Os gráficos agora leem o tema do utilizador (`var(--brand)`, `var(--receita)`) via CSS, adaptando-se instantaneamente ao Dark Mode.
- **PWA Aprimorado:** `sw.js` limpo e otimizado com estratégia Network-First para a app e Cache-First para assets. Adicionada página offline moderna.
- **Admin Hacker Terminal:** O visualizador de logs do administrador agora parece um terminal de código real, com syntax highlighting e auto-scroll. E o painel tem download direto da DB.

---

## 🚀 ROADMAP: O que pode ser feito no Futuro (v48+)
1. **Open Finance (Open Banking):** Ativar totalmente a integração com a API da *Pluggy* ou *Belvo* para puxar as transações bancárias automaticamente todos os dias, eliminando a necessidade de ficheiros CSV.
2. **Migração para PostgreSQL:** Para escalar a aplicação para milhares de utilizadores simultâneos, migrar o `database.py` de SQLite para PostgreSQL usando SQLAlchemy.
3. **Gamificação:** Criar *Badges* (medalhas) e *Streaks* (dias seguidos a poupar) baseados no Score de Saúde Financeira.
4. **Dashboards Personalizáveis:** Permitir que o utilizador arraste e solte (Drag & Drop) os *KPI cards* do Painel inicial para a ordem que preferir.
5. **Gestão de Investimentos Avançada:** Ligar a API da Bovespa/Yahoo Finance para gerar gráficos de *Yield* (Rendimento) histórico do Património Variável.
6. **Exportação Contabilística:** Gerar ficheiros SAF-T ou formatos estandardizados para o utilizador enviar diretamente ao contabilista.

---


---

## v50 — Bugs Críticos, Melhorias e Novas Funcionalidades
**Data:** Março de 2026

### 🔴 Alta Prioridade — Implementado

**FIX-REV-002 (CRÍTICO) — Reversão de fatura ao deletar lançamento de cartão pago**
- **Causa:** Ao deletar um lançamento de cartão de crédito cuja fatura já havia sido paga, o saldo da conta bancária não era estornado. O dinheiro era contabilizado como gasto, mas o lançamento desaparecia.
- **Solução:** Em `deletar_lancamento()`, adicionada verificação do campo `cartao_id` no `meio_pagamento`. Se existir registro em `pagamentos_fatura` para aquele cartão/mês, o valor deste lançamento específico é estornado da `conta_id` que realizou o pagamento.
- **Arquivo:** `blueprints/lancamentos.py`

**NOVO-BANCOS-001 — Bradesco, Santander, C6 Bank e XP em BANCOS_ASSINATURAS**
- Adicionados 8 perfis de CSV (corrente + cartão) para os bancos solicitados.
- Bradesco: cabeçalho com "Histórico", "Débito (R$)", "Crédito (R$)", "Saldo (R$)"
- Santander: cabeçalho com "Dependência Origem", "Data do Balancete"
- C6 Bank: cabeçalho com "Data lançamento"/"Data Compra", "Estabelecimento"
- XP Investimentos: cabeçalho com "Movimentação"/"Data da Transação"
- **Arquivo:** `blueprints/importacao.py`

---

### 🟠 Média Prioridade — Implementado

**NOVO-GAUGE-001 — Gauge SVG animado para Score de Saúde Financeira**
- Substituído o par (número grande + barra de progresso) por um gauge semicircular SVG.
- Animação CSS `stroke-dashoffset` com transição cúbica (1.2s).
- Acessível via `role="img"` e `aria-label` com o score atual.
- **Arquivo:** `templates/dashboard.html`

**NOVO-SKELETON-001 — Skeleton loading nos cards de KPI**
- CSS com `@keyframes skeletonShimmer` para shimmer effect.
- JS: cards entram com `opacity:0` e fazem fade-in escalonado (60ms por card) via `requestAnimationFrame`.
- **Arquivo:** `templates/dashboard.html`

**NOVO-RECORR-001 — Recorrências semanal e anual (suporte completo)**
- Migração v50 adiciona colunas `frequencia TEXT DEFAULT 'mensal'`, `dia_semana INTEGER`, `mes_vencimento INTEGER`.
- `gerar_recorrentes_do_mes()` refatorada com helper `_criar_lancamento_rec()`, tratando os 3 modos:
  - **Mensal** (padrão): comportamento original, dia do mês.
  - **Semanal**: gera lançamento para cada ocorrência do `dia_semana` (0=Seg..6=Dom) no mês.
  - **Anual**: gera lançamento apenas no `mes_vencimento` especificado.
- UI do formulário com seletor de frequência e campos dinâmicos (JS `toggleFrequenciaOpts`).
- Tabela de listagem exibe badge diferente para cada frequência.
- **Arquivos:** `database.py`, `blueprints/common.py`, `blueprints/patrimonio.py`, `templates/recorrentes.html`

**NOVO-SAC-PRICE-001 — Comparativo SAC vs Price detalhado no simulador**
- Novo endpoint `POST /api/financiamento/comparativo` retorna ambas as tabelas, totais, juros e economia.
- Inclui gráfico de evolução de saldo devedor (pontos a cada N parcelas, máx. 24).
- Frontend: botão "SAC × Price" ao lado de "Ver Amortização"; painel de resumo lado a lado + tabela de 12 parcelas comparativas.
- Destaque em verde quando o SAC economiza mais em juros.
- **Arquivos:** `blueprints/financiamento.py`, `templates/financiamentos.html`

**NOVO-BENTO-001 — Bento grid layout para o dashboard em telas grandes (≥1400px)**
- KPI row com `display:grid; grid-template-columns: repeat(6, 1fr)` em ultra-wide.
- **Arquivo:** `templates/dashboard.html`

---

### 🟡 Baixa Prioridade — Implementado

**NOVO-FLUXO-001 — Gráfico de saldo projetado 30 dias**
- `calcular_fluxo_caixa_90dias()` (já existente) é chamado no dashboard; 4 primeiras semanas são serializadas como `fluxo_30dias` (JSON).
- Chart.js line chart com 3 séries: Saldo Projetado (fill), Entradas (dashed), Saídas (dashed).
- Card com link para "Gerenciar Recorrentes".
- **Arquivos:** `blueprints/dashboard.py`, `templates/dashboard.html`

**WCAG-001 — Revisão de contraste WCAG 2.1 AA em templates de erro**
- `color: #6B7280` (contrast ratio 4.0:1 — WCAG AA Falha) → `color: #4B5563` (contrast ratio 5.9:1 — ✅ WCAG AA)
- Aplicado em `403.html`, `404.html`, `500.html`, `429.html`.

**NOVO-PROG-001 — Progressive loading para arquivos OFX grandes (>5 MB)**
- Detecta arquivos OFX com tamanho > 5 MB após leitura.
- Exibe flash warning com tamanho em MB e número de transações detectadas.
- **Arquivo:** `blueprints/importacao.py`

---

### 📦 Arquivos modificados na v50

| Arquivo | Mudança |
|---------|---------|
| `settings.py` | `APP_VERSION` → `v50-patch` |
| `blueprints/lancamentos.py` | FIX-REV-002: estorno de fatura ao deletar lançamento de cartão pago |
| `blueprints/importacao.py` | NOVO-BANCOS-001: Bradesco, Santander, C6, XP; NOVO-PROG-001: aviso OFX grande |
| `blueprints/financiamento.py` | NOVO-SAC-PRICE-001: endpoint `/api/financiamento/comparativo` |
| `blueprints/dashboard.py` | NOVO-FLUXO-001: `fluxo_30dias` via `calcular_fluxo_caixa_90dias` |
| `blueprints/common.py` | NOVO-RECORR-001: `gerar_recorrentes_do_mes` com semanal/anual |
| `blueprints/patrimonio.py` | NOVO-RECORR-001: INSERT com `frequencia`, `dia_semana`, `mes_vencimento` |
| `database.py` | NOVO-RECORR-001: migração v50 (3 colunas em `recorrentes`) |
| `templates/dashboard.html` | NOVO-GAUGE-001, NOVO-SKELETON-001, NOVO-FLUXO-001, NOVO-BENTO-001 |
| `templates/recorrentes.html` | NOVO-RECORR-001: UI completa com frequência semanal/anual |
| `templates/financiamentos.html` | NOVO-SAC-PRICE-001: botão + painel comparativo |
| `templates/403.html` | WCAG-001: contraste corrigido |
| `templates/404.html` | WCAG-001: contraste corrigido |
| `templates/500.html` | WCAG-001: contraste corrigido |
| `templates/429.html` | WCAG-001: contraste corrigido |

## Histórico Antigo

### v46 — Correções Iniciais (06/03/2026)
- **BUG-010:** `</div>` extra em `importar_revisar.html` removido.
- **BUG-011:** `meta theme-color` atualizado dinamicamente.

### v43 — Tema e Cores
- **TEMA-001:** Injeção dinâmica de `tema_cor` via `session`.

### v34 a v42
- Implementação inicial das colunas base e lógica de auth.
---
## v47 — Patch Abrangente de Correções e Melhorias (2026-03-16)

### 🐛 Correções de Bugs (Bug Fixes)

**FIX-1: Assistente IA — Criação de cartão/conta não aparecia no sistema**
- **Causa:** Após criar via IA, o link "Ver agora" apontava para `/conta-cartao` (visão)
  ao invés de `/configurar-contas` (onde o cartão cadastrado fica visível).
- **Solução:** Atualizado mapa de links pós-ação: `criar_cartao` e `criar_conta` agora
  redirecionam para `/configurar-contas`.
- **Arquivo:** `templates/assistente.html`

**FIX-2: Lançamento Expresso — Meio de pagamento não detectava cartão por nome**
- **Causa:** A função `_extrair_meio_pagamento` sempre usava o primeiro cartão/conta
  sem considerar o nome mencionado no texto.
- **Solução:** Função melhorada para buscar cartão/conta pelo nome mencionado no texto,
  com fallback inteligente para o primeiro disponível.
- **Arquivo:** `blueprints/lancar_texto.py`

**FIX-3: Normalização de terminologia (TIPO / Natureza / Fluxo)**
- **Causa:** A coluna da tabela de lançamentos mostrava "TIPO" enquanto outras telas
  usam "Natureza". Os badges mostravam "ENT"/"SAI" em vez de "Entrada"/"Saída".
- **Solução:** Renomeado para "NATUREZA" e badges atualizados para "Entrada"/"Saída".
- **Arquivo:** `templates/lancamentos.html`

**FIX-4: Service Worker — App desaparecia após reiniciar celular**
- **Causa:** O SW não tinha estratégia de keep-alive e o registro não era renovado
  ao retornar ao app.
- **Solução:** 
  - Atualizado para v47-stable com Periodic Background Sync.
  - Adicionado handler de mensagem KEEP_ALIVE.
  - Registro do SW atualizado com `updateViaCache: 'none'`.
  - Renovação automática ao retornar ao app (visibilitychange).
- **Arquivos:** `static/sw.js`, `templates/base.html`

**FIX-5: Menu Desktop — Consórcios e Financiamentos ausentes**
- **Causa:** O menu "Mais" não tinha os itens de Financiamentos e Consórcios
  que existiam apenas no menu mobile offcanvas.
- **Solução:** Adicionados ao dropdown "Gestão de Caixa" no menu desktop.
- **Arquivo:** `templates/base.html`

**FIX-6: Menu Mobile — Seção "Recentes" duplicada**
- **Causa:** O offcanvas tinha dois blocos `menu-recentes-section` idênticos.
- **Solução:** Removida a duplicata.
- **Arquivo:** `templates/base.html`

**FIX-7: Nomes inconsistentes entre web e mobile**
- **Causa:** Mobile mostrava "Extrato" onde o desktop mostrava "Transações".
- **Solução:** Normalizado para "Transações" em ambas as versões.
- **Arquivo:** `templates/base.html`

**FIX-8: Burn Rate — Função JS não definida (fpExplicarBurnRate)**
- **Causa:** O botão de ajuda do Burn Rate chamava `fpExplicarBurnRate()` que não
  estava definida no dashboard (existia apenas no icones.js como `alert()`).
- **Solução:** Adicionada função modal bonita diretamente no dashboard, e melhorada
  no icones.js para não usar `alert()`.
- **Arquivos:** `templates/dashboard.html`, `static/icones.js`

**FIX-9: PIX vinculado às contas**
- **Causa:** PIX aparecia como opção genérica sem vinculação com conta bancária.
- **Solução:** Adicionado grupo "Pix (por conta)" no seletor de meio de pagamento,
  com normalização `pix_X → conta_X` no backend.
- **Arquivos:** `templates/lancamentos.html`, `blueprints/lancamentos.py`

### ✨ Novas Funcionalidades

**NOVO-1: Guia de início rápido no Orçamento**
- Card de boas-vindas quando o orçamento está vazio, com botões de ação rápida:
  "Projetar com IA", "Clonar Mês Anterior", "Assistente Guiado".
- Explicação didática de como funciona o sistema de orçamento.
- **Arquivo:** `templates/orcamento.html`

**NOVO-2: Ícones expandidos para bancos, cartões, serviços e streamings**
- +80 novos ícones: teleoperadoras (Claro, Vivo, TIM), delivery (iFood, Rappi),
  saúde (Amil, Unimed, Hapvida), educação (Coursera, Udemy, Duolingo),
  e-commerce (Mercado Livre, Shopee, Magalu), concessionárias de energia, água, gás,
  investimentos (CDB, LCI, LCA, Tesouro), consórcios, financiamentos.
- **Arquivo:** `static/icones.js`

**NOVO-3: Explicação modal de Burn Rate**
- Substituído o `alert()` básico por um modal bonito e explicativo.
- **Arquivos:** `templates/dashboard.html`, `static/icones.js`

### 📦 Análise de Concorrentes Incorporada
Baseado na análise de PlannerFin, Pluma Finance, Visor Finance, Pierre Finance,
Contas Online e Seu Dinheiro Planejado, as seguintes práticas foram incorporadas:
- Guia de início rápido (inspirado em PlannerFin)
- PIX vinculado às contas (melhor UX como no Contas Online)
- Ícones intuitivos para serviços (inspirado em todos os concorrentes)
- Explicações in-context (didática dos melhores apps)
