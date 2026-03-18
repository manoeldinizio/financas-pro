/**
 * icones.js — FinançasPro
 * Mapeamento de ícones para bancos, cartões, streamings e serviços.
 * Usado globalmente (carregado em base.html).
 */

// ── Mapa: palavra-chave → emoji ────────────────────────────────────────────
const _ICONE_MAP = {
  // Bancos brasileiros
  "nubank":        "🟣", "nu ":          "🟣",
  "itaú":          "🟠", "itau":         "🟠",
  "bradesco":      "🔴", "bradesco next": "🔴",
  "santander":     "🔴",
  "caixa":         "🔵", "cef":          "🔵",
  "banco do brasil": "🟡", "bb ":        "🟡",
  "inter":         "🟠",
  "c6":            "⚫",
  "xp":            "⚫",
  "btg":           "🟡",
  "safra":         "🔵",
  "sicoob":        "🟢", "sicredi":      "🟢",
  "original":      "🟢",
  "picpay":        "🟢",
  "mercado pago":  "🔵",
  "pagbank":       "🔵", "pagseguro":    "🔵",
  "ame digital":   "🔴",
  "will bank":     "🟡",
  "next":          "🟢",
  "neon":          "🔵",
  "banese":        "🔵",
  "banrisul":      "🔵",
  "daycoval":      "🔵",
  "bmg":           "🟣",
  "sofisa":        "🔵",
  "modal":         "🔵",
  "avenue":        "🔵",
  "wise":          "🟢",
  "revolut":       "⚫",
  "paypal":        "🔵",
  // Serviços de delivery e alimentação
  "ifood":          "🛵", "rappi":         "🛵", "uber eats":     "🛵",
  "james delivery": "🛵", "loggi":         "📦",

  // Transporte / mobilidade
  "uber":           "🚗", "99":            "🚕", "cabify":        "🚗",
  "bla bla car":    "🚌", "latam":         "✈️", "gol":           "✈️",
  "azul":           "✈️", "tam":           "✈️",

  // Telecom e internet
  "claro":          "📱", "vivo":          "📱", "tim":           "📱",
  "oi ":            "📱", "nextel":        "📱", "net ":          "📡",
  "sky":            "📡", "algar":         "📡", "brisanet":      "📡",
  "desktop":        "📡", "vivo fibra":    "📡",

  // Saúde
  "amil":           "🏥", "bradesco saúde":"🏥", "unimed":        "🏥",
  "sulamerica":     "🏥", "notredame":     "🏥", "hapvida":       "🏥",
  "drogasil":       "💊", "raia":          "💊", "ultrafarma":    "💊",
  "farmácia":       "💊", "farmacia":      "💊",

  // Educação
  "coursera":       "📚", "udemy":         "📚", "duolingo":      "🦜",
  "alura":          "📚", "rocketseat":    "🚀", "dio":           "📚",
  "escola":         "🎓", "faculdade":     "🎓", "universidade":  "🎓",

  // Casa e serviços
  "mercado livre":  "🛒", "americanas":    "🛒", "shopee":        "🛒",
  "magalu":         "🛒", "amazon":        "📦", "magazine luiza":"🛒",
  "casas bahia":    "🛒", "leroy merlin":  "🏠", "telhanorte":    "🏠",
  
  // Financeiras e crédito
  "cred":           "💳", "creditas":      "💳",
  "portocred":      "💳", "omni":          "💳",
  "empréstimo":     "🏦", "emprestimo":    "🏦",
  "financiamento":  "🏡", "consórcio":     "🤝", "consorcio":     "🤝",
  
  // Categorias especiais
  "salário":        "💰", "salario":       "💰",
  "freelance":      "💻", "freela":        "💻",
  "aluguel":        "🏠", "condomínio":    "🏢", "condominio":    "🏢",
  "energia":        "⚡", "luz ":          "⚡", "cemig":         "⚡",
  "copel":          "⚡", "coelba":        "⚡", "enel":          "⚡",
  "água":           "💧", "agua ":         "💧", "sabesp":        "💧",
  "gás":            "🔥", "gas ":          "🔥", "comgas":        "🔥",
  "iptu":           "🏛️", "ipva":          "🚗", "dpvat":         "🚗",
  "seguro":         "🛡️",
  "academia":       "💪", "smartfit":      "💪", "bluefit":       "💪",
  "supermercado":   "🛒", "carrefour":     "🛒", "extra ":        "🛒",
  "pão de açúcar":  "🛒", "hortifruti":    "🥦",
  "padaria":        "🥖", "açougue":       "🥩",
  "pet shop":       "🐾", "petlove":       "🐾", "cobasi":        "🐾",
  "livelo":         "🎁", "esfera":        "🎁", "smiles":        "🎁",
  "investimento":   "📈", "ações":         "📈", "acoes":         "📈",
  "tesouro":        "📊", "fundo":         "📊", "renda fixa":    "💰",
  "cdb":            "💰", "lci":           "💰", "lca":           "💰",


  // Cartões de crédito / bandeiras
  "visa":          "💳",
  "mastercard":    "💳", "master":       "💳",
  "elo":           "💳",
  "amex":          "💳", "american express": "💳",
  "hipercard":     "💳",
  "diners":        "💳",
  "discover":      "💳",
  "cabal":         "💳",
  "hiper":         "💳",
  "cartão":        "💳", "cartao":       "💳",
  "crédito":       "💳", "credito":      "💳",

  // Streamings e assinaturas digitais
  "netflix":       "🎬",
  "amazon prime":  "🎬", "prime video":  "🎬",
  "disney":        "🎬", "disney+":      "🎬",
  "hbo":           "🎬", "max":          "🎬",
  "paramount":     "🎬",
  "apple tv":      "🎬",
  "globoplay":     "🎬",
  "mubi":          "🎬",
  "crunchyroll":   "🎬",
  "youtube premium":"📺", "youtube":     "📺",
  "spotify":       "🎵",
  "deezer":        "🎵",
  "apple music":   "🎵",
  "tidal":         "🎵",
  "amazon music":  "🎵",
  "xbox game pass":"🎮", "game pass":    "🎮",
  "playstation":   "🎮", "ps plus":      "🎮",
  "ea play":       "🎮",
  "nintendo":      "🎮",
  "steam":         "🎮",
  "twitch":        "🎮",
  "adobe":         "🖥️",
  "microsoft 365": "🖥️", "office 365":  "🖥️",
  "google one":    "🖥️", "google workspace":"🖥️",
  "icloud":        "🖥️", "apple one":   "🖥️",
  "dropbox":       "🖥️",
  "notion":        "🖥️",
  "canva":         "🖥️",
  "figma":         "🖥️",
  "chatgpt":       "🤖", "openai":       "🤖",
  "gemini":        "🤖",
  "claude":        "🤖", "anthropic":    "🤖",
  "github copilot":"🤖",

  // Utilidades / contas
  "energia":       "⚡", "luz":          "⚡", "enel":        "⚡",
  "cpfl":          "⚡", "cemig":        "⚡", "coelba":      "⚡",
  "água":          "💧", "agua":         "💧", "saneamento":  "💧",
  "sabesp":        "💧", "embasa":       "💧",
  "gás":           "🔥", "gas":          "🔥", "comgás":      "🔥",
  "internet":      "🌐", "fibra":        "🌐",
  "claro":         "📡", "vivo":         "📡", "tim":         "📡",
  "oi":            "📡", "nextel":       "📡",
  "net":           "📡",
  "sky":           "📡", "directv":      "📡",
  "aluguel":       "🏠", "renda":        "🏠", "condomínio":  "🏠",
  "condominio":    "🏠",
  "iptu":          "🏛️", "ipva":        "🏛️",
  "seguro":        "🛡️",
  "plano de saúde":"🏥", "plano saude":  "🏥", "unimed":      "🏥",
  "amil":          "🏥", "hapvida":      "🏥", "bradesco saude":"🏥",
  "academia":      "💪", "gym":          "💪", "crossfit":    "💪",
  "mensalidade":   "📚", "escola":       "📚", "faculdade":   "📚",
  "salário":       "💼", "salario":      "💼",
  "pix":           "🔑",
  "ted":           "🏦", "doc":          "🏦",
  "transferência": "🔁", "transferencia":"🔁",

  // Transporte
  "uber":          "🚗", "99":           "🚗",
  "combustível":   "⛽", "combustivel":  "⛽", "gasolina":    "⛽", "posto":       "⛽",
  "estacionamento":"🅿️",
  "ônibus":        "🚌", "onibus":       "🚌", "metrô":       "🚇", "metro":       "🚇",
  "trem":          "🚆",

  // Alimentação
  "ifood":         "🛵", "rappi":        "🛵",
  "mercado":       "🛒", "supermercado": "🛒", "atacadão":    "🛒",
  "restaurante":   "🍽️", "lanchonete":  "🍽️",
  "padaria":       "🥖",
  "farmácia":      "💊", "farmacia":     "💊", "drogaria":    "💊",
};

/**
 * Retorna o emoji correspondente ao nome de uma conta, cartão ou serviço.
 * @param {string} nome
 * @param {string} fallback - emoji padrão se não encontrar
 * @returns {string}
 */
function fpGetIcone(nome, fallback) {
  if (!nome) return fallback || "💰";
  var n = nome.toLowerCase();
  for (var key in _ICONE_MAP) {
    if (n.includes(key)) return _ICONE_MAP[key];
  }
  // Heurísticas genéricas
  if (n.includes("conta") || n.includes("bank") || n.includes("banco")) return "🏦";
  if (n.includes("cartão") || n.includes("cartao") || n.includes("card")) return "💳";
  if (n.includes("invest")) return "📈";
  if (n.includes("poupan")) return "🐷";
  return fallback || "💰";
}

/**
 * Aplica ícones automaticamente a todos os elementos com data-fp-icone.
 * Uso no HTML: <span data-fp-icone="Nubank"></span>
 */
function fpAplicarIcones() {
  document.querySelectorAll("[data-fp-icone]").forEach(function(el) {
    el.textContent = fpGetIcone(el.getAttribute("data-fp-icone"), el.textContent || "💰");
  });
}

// ── Enriquece selects de contas/cartões com ícones ─────────────────────────
function fpEnriquecerSelects() {
  document.querySelectorAll("select").forEach(function(sel) {
    Array.from(sel.options).forEach(function(opt) {
      var v = opt.value || "";
      var t = opt.text || "";
      // Já tem emoji no início? Pula.
      if (/^\p{Emoji}/u.test(t.trim()) || /^[-–]/.test(t.trim())) return;
      // Tenta pelo value (conta_N, cartao_N)
      var icone = "";
      if (v.startsWith("conta_") || v.startsWith("cartao_") || t) {
        icone = fpGetIcone(t, "");
      }
      if (icone && !t.startsWith(icone)) {
        opt.text = icone + " " + t;
      }
    });
  });
}

// ── Tooltip para "Burn rate" ───────────────────────────────────────────────
function fpExplicarBurnRate(el) {
  var msg = 'Burn rate mostra se o ritmo do gasto está compatível com o momento do mês.\n\n'
    + '• < 70% do mês = no ritmo certo ✅\n'
    + '• 70-90% = atenção ⚠️\n'
    + '• > 90% = risco de estouro 🚨\n\n'
    + 'Ex.: se o mês tem 30 dias e você já usou 80% do orçamento no dia 15, o burn rate está 2× mais rápido que o ideal.';
  alert(msg);
}

// ── Inicialização automática ───────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", function() {
  fpAplicarIcones();

  // Adiciona tooltip de ajuda nos badges de burn-rate
  document.querySelectorAll(".burn-rate-badge, [data-burn-rate]").forEach(function(el) {
    el.style.cursor = "help";
    el.title = "Clique para saber o que é Burn Rate";
    el.addEventListener("click", function() { fpExplicarBurnRate(el); });
  });

  // Adiciona ícones nos selects de meio de pagamento após breve delay
  setTimeout(fpEnriquecerSelects, 200);
});
