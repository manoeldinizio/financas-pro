# FinançasPro — Log de Versões e Arquitetura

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

## Histórico Antigo

### v46 — Correções Iniciais (06/03/2026)
- **BUG-010:** `</div>` extra em `importar_revisar.html` removido.
- **BUG-011:** `meta theme-color` atualizado dinamicamente.

### v43 — Tema e Cores
- **TEMA-001:** Injeção dinâmica de `tema_cor` via `session`.

### v34 a v42
- Implementação inicial das colunas base e lógica de auth.