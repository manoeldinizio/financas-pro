/**
 * icones.js — FinançasPro
 * Ícones contextuais para categorias e logos originais para bancos/apps.
 */

const FP_EMOJI_ICON_MAP = {
  "alimentação": "🍽️",
  "assinaturas": "📺",
  "beleza": "💄",
  "casa": "🏠",
  "comunicação": "📡",
  "doações": "🎁",
  "educação": "🎓",
  "eletrônicos": "💻",
  "impostos": "📋",
  "investimento": "📈",
  "lazer": "🎉",
  "moradia": "🏠",
  "pet": "🐾",
  "saúde": "🏥",
  "seguro": "🛡️",
  "supermercado": "🛒",
  "transporte": "🚗",
  "uber": "🚗",
  "99": "🚕",
  "ifood": "🛵",
  "rappi": "🛵",
  "pix": "🔑",
  "cartão": "💳",
  "cartao": "💳",
  "conta": "🏦",
  "banco": "🏦",
  "salário": "💰",
  "salario": "💰",
  "aluguel": "🏠",
  "internet": "🌐",
  "luz": "⚡",
  "energia": "⚡",
  "água": "💧",
  "agua": "💧",
  "gás": "🔥",
  "gas": "🔥",
  "farmácia": "💊",
  "farmacia": "💊",
  "netflix": "🎬",
  "spotify": "🎵",
  "youtube": "📺",
  "chatgpt": "🤖",
  "openai": "🤖"
};

const FP_BRAND_ICON_MAP = [
  { keys: ["nubank", "nu ultravioleta"], slug: "nubank", color: "820ad1", fallback: "🟣" },
  { keys: ["itaú", "itau"], slug: "itau", color: "ec7000", fallback: "🟠" },
  { keys: ["bradesco"], slug: "bradesco", color: "cc092f", fallback: "🔴" },
  { keys: ["santander"], slug: "santander", color: "ec0000", fallback: "🔴" },
  { keys: ["caixa"], slug: "caixa", color: "0066b3", fallback: "🔵" },
  { keys: ["banco do brasil"], slug: "bancodobrasil", color: "ffdf00", fallback: "🟡" },
  { keys: ["inter", "banco inter"], slug: "bancointer", color: "ff7a00", fallback: "🟠" },
  { keys: ["c6"], slug: "c6bank", color: "000000", fallback: "⚫" },
  { keys: ["picpay"], slug: "picpay", color: "21c25e", fallback: "🟢" },
  { keys: ["mercado pago"], slug: "mercadopago", color: "00b1ea", fallback: "🔵" },
  { keys: ["pagbank", "pagseguro"], slug: "pagseguro", color: "ffc400", fallback: "🟡" },
  { keys: ["paypal"], slug: "paypal", color: "003087", fallback: "🔵" },
  { keys: ["wise"], slug: "wise", color: "9fe870", fallback: "🟢" },
  { keys: ["revolut"], slug: "revolut", color: "191c1f", fallback: "⚫" },
  { keys: ["ifood"], slug: "ifood", color: "ea1d2c", fallback: "🛵" },
  { keys: ["uber"], slug: "uber", color: "000000", fallback: "🚗" },
  { keys: ["telegram"], slug: "telegram", color: "26a5e4", fallback: "✈️" },
  { keys: ["whatsapp"], slug: "whatsapp", color: "25d366", fallback: "💬" },
  { keys: ["spotify"], slug: "spotify", color: "1db954", fallback: "🎵" },
  { keys: ["netflix"], slug: "netflix", color: "e50914", fallback: "🎬" },
  { keys: ["youtube"], slug: "youtube", color: "ff0000", fallback: "📺" },
  { keys: ["amazon prime", "prime video", "amazon"], slug: "amazon", color: "ff9900", fallback: "📦" },
  { keys: ["google drive", "google one", "google workspace", "google"], slug: "google", color: "4285f4", fallback: "🟦" },
  { keys: ["apple", "icloud"], slug: "apple", color: "000000", fallback: "🍎" },
  { keys: ["notion"], slug: "notion", color: "000000", fallback: "⬛" },
  { keys: ["canva"], slug: "canva", color: "00c4cc", fallback: "🔷" },
  { keys: ["figma"], slug: "figma", color: "f24e1e", fallback: "🎨" },
  { keys: ["chatgpt", "openai"], slug: "openai", color: "10a37f", fallback: "🤖" },
  { keys: ["claude", "anthropic"], slug: "anthropic", color: "d97757", fallback: "🤖" },
  { keys: ["github"], slug: "github", color: "181717", fallback: "🐙" },
  { keys: ["adobe"], slug: "adobe", color: "ff0000", fallback: "🟥" },
  { keys: ["dropbox"], slug: "dropbox", color: "0061ff", fallback: "📦" }
];

function fpNormalizeLabel(value) {
  return String(value || "")
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .trim();
}

function fpGetIcone(nome, fallback) {
  const normalized = fpNormalizeLabel(nome);
  if (!normalized) return fallback || "💰";

  for (const key in FP_EMOJI_ICON_MAP) {
    if (normalized.includes(fpNormalizeLabel(key))) return FP_EMOJI_ICON_MAP[key];
  }

  if (normalized.includes("invest")) return "📈";
  if (normalized.includes("poupan")) return "🐷";
  if (normalized.includes("card")) return "💳";
  if (normalized.includes("bank")) return "🏦";
  return fallback || "💰";
}

function fpResolveBrandMeta(nome) {
  const normalized = fpNormalizeLabel(nome);
  if (!normalized) return null;
  return FP_BRAND_ICON_MAP.find((entry) => entry.keys.some((key) => normalized.includes(fpNormalizeLabel(key)))) || null;
}

function fpRenderBrandIcon(el, nome) {
  if (!el) return;
  const meta = fpResolveBrandMeta(nome);
  const fallback = fpGetIcone(nome, "💠");
  el.classList.add("fp-brand-icon");

  if (!meta) {
    el.textContent = fallback;
    return;
  }

  const img = document.createElement("img");
  img.src = `https://cdn.simpleicons.org/${meta.slug}/${meta.color}`;
  img.alt = nome || meta.slug;
  img.loading = "lazy";
  img.referrerPolicy = "no-referrer";
  img.onerror = function () {
    el.textContent = meta.fallback || fallback;
  };

  el.innerHTML = "";
  el.appendChild(img);
}

function fpAplicarIcones() {
  document.querySelectorAll("[data-fp-icone]").forEach(function (el) {
    el.textContent = fpGetIcone(el.getAttribute("data-fp-icone"), el.textContent || "💰");
  });

  document.querySelectorAll("[data-fp-brand], [data-fp-app]").forEach(function (el) {
    const label = el.getAttribute("data-fp-brand") || el.getAttribute("data-fp-app") || "";
    fpRenderBrandIcon(el, label);
  });
}

function fpEnriquecerSelects() {
  document.querySelectorAll("select").forEach(function (sel) {
    Array.from(sel.options).forEach(function (opt) {
      const text = opt.text || "";
      if (!text.trim()) return;
      if (/^[^\w\s]/u.test(text.trim())) return;
      const icon = fpGetIcone(text, "");
      if (icon && !text.trim().startsWith(icon)) {
        opt.text = `${icon} ${text}`;
      }
    });
  });
}

function fpExplicarBurnRate() {
  const msg = [
    "Burn Rate compara quanto do orçamento já foi usado com o quanto do mês já passou.",
    "",
    "• Abaixo de 70% = ritmo saudável ✅",
    "• Entre 70% e 90% = atenção ⚠️",
    "• Acima de 90% = risco de estouro 🚨",
    "",
    "Exemplo: se metade do mês passou e 80% do orçamento já foi consumido, o gasto está acelerado."
  ].join("\n");
  alert(msg);
}

document.addEventListener("DOMContentLoaded", function () {
  fpAplicarIcones();

  document.querySelectorAll(".burn-rate-badge, [data-burn-rate]").forEach(function (el) {
    el.style.cursor = "help";
    el.title = "Clique para entender o burn rate";
    el.addEventListener("click", function () {
      fpExplicarBurnRate();
    });
  });

  setTimeout(fpEnriquecerSelects, 200);
});
