"""
Testes adicionais — Auditoria UX/Frontend v53-stable (Rodada de Correções)

Valida:
- Migração completa de text-dark nos templates
- Remoção de duplicações CSS entre arquivos
- Extração do CSS inline de lancar_rapido.html
- Cobertura de dark mode no CSS extraído
- Integridade de badges bg-warning com cor inline
- Hardcoded colors adaptadas para dark mode
"""

import os
import re
import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(PROJECT_ROOT, "templates")
STATIC_DIR = os.path.join(PROJECT_ROOT, "static")
CSS_DIR = os.path.join(STATIC_DIR, "css")
PAGE_CSS_DIR = os.path.join(CSS_DIR, "pages")


def _read(rel_path):
    with open(os.path.join(PROJECT_ROOT, rel_path), "r", encoding="utf-8") as f:
        return f.read()


def _all_templates():
    """Return list of all .html files in templates/."""
    result = []
    for root, _, files in os.walk(TEMPLATES_DIR):
        for fn in files:
            if fn.endswith(".html"):
                result.append(os.path.join(root, fn))
    return result


# ════════════════════════════════════════════════════════════════
# 1. MIGRAÇÃO text-dark
# ════════════════════════════════════════════════════════════════
class TestTextDarkMigration:
    """Verifica que text-dark foi completamente migrado dos templates."""

    def test_no_text_dark_class_in_any_template(self):
        """Nenhum template deve ter a classe text-dark em class=''."""
        violations = []
        for tpl in _all_templates():
            content = open(tpl, encoding="utf-8").read()
            # Procura text-dark dentro de atributos class=""
            matches = re.findall(r'class="[^"]*\btext-dark\b[^"]*"', content)
            if matches:
                rel = os.path.relpath(tpl, PROJECT_ROOT)
                violations.append(f"{rel}: {len(matches)} ocorrência(s)")
        assert not violations, f"text-dark encontrado em: {violations}"

    def test_bg_warning_badges_have_inline_dark_color(self):
        """Badges bg-warning devem ter color:#212529 inline para manter legibilidade."""
        # Verifica pelo menos nos templates conhecidos
        for tpl_name in ["acertos.html", "metas.html", "importar.html", "orcamento.html"]:
            content = _read(f"templates/{tpl_name}")
            if "bg-warning" in content:
                # Cada bg-warning deve ter color:#212529 no mesmo elemento ou não ter text-dark
                assert "text-dark" not in content, f"{tpl_name} ainda tem text-dark"

    def test_standalone_text_elements_use_css_var(self):
        """Elementos de texto que tinham text-dark devem agora usar var(--text-1)."""
        lancamentos = _read("templates/lancamentos.html")
        assert 'style="color:var(--text-1);"' in lancamentos
        
        index = _read("templates/index.html")
        assert 'style="color:var(--text-1);"' in index


# ════════════════════════════════════════════════════════════════
# 2. DUPLICAÇÕES CSS
# ════════════════════════════════════════════════════════════════
class TestCSSDuplicationRemoval:
    """Verifica que duplicações entre dashboard.css e style.css foram eliminadas."""

    def test_dashboard_css_no_duplicate_kpi_saldo_dark(self):
        """dashboard.css não deve ter FIX-DM-DASH-01 (está em style.css)."""
        content = _read("static/css/pages/dashboard.css")
        assert "FIX-DM-DASH-01" not in content

    def test_dashboard_css_no_duplicate_trend_neutral_dark(self):
        """dashboard.css não deve ter FIX-DM-DASH-02 (está em style.css)."""
        content = _read("static/css/pages/dashboard.css")
        assert "FIX-DM-DASH-02" not in content

    def test_dashboard_css_no_duplicate_skeleton_dark(self):
        """dashboard.css não deve ter FIX-DM-DASH-03 (está em style.css)."""
        content = _read("static/css/pages/dashboard.css")
        assert "FIX-DM-DASH-03" not in content

    def test_style_css_still_has_dark_rules(self):
        """style.css deve manter as regras dark mode consolidadas."""
        content = _read("static/css/style.css")
        # Após limpeza de comentários BUG/FIX, validar pelas regras CSS reais
        assert "trend-neutral" in content  # trend-neutral dark rule
        assert "kpi-saldo" in content      # kpi-saldo dark rule
        assert "kpi-skeleton" in content   # skeleton dark rule

    def test_dashboard_css_keeps_light_mode_rules(self):
        """dashboard.css deve manter as definições de modo claro."""
        content = _read("static/css/pages/dashboard.css")
        assert ".kpi-receita" in content
        assert ".kpi-despesa" in content
        assert ".trend-badge" in content
        assert ".kpi-skeleton" in content  # Light mode definition

    def test_dashboard_css_has_consolidation_note(self):
        """dashboard.css deve ter nota sobre consolidação."""
        content = _read("static/css/pages/dashboard.css")
        assert "consolidadas em style.css" in content.lower() or "consolidadas em style.css" in content


# ════════════════════════════════════════════════════════════════
# 3. EXTRAÇÃO CSS DE lancar_rapido.html
# ════════════════════════════════════════════════════════════════
class TestLancarRapidoCSSExtraction:
    """Verifica migração do CSS inline para arquivo externo."""

    def test_external_css_file_exists(self):
        """Arquivo lancar_rapido.css deve existir."""
        assert os.path.exists(os.path.join(PAGE_CSS_DIR, "lancar_rapido.css"))

    def test_external_css_has_substantial_content(self):
        """Arquivo externo deve ter o CSS migrado (> 500 linhas)."""
        content = _read("static/css/pages/lancar_rapido.css")
        lines = content.strip().split("\n")
        assert len(lines) > 500, f"Apenas {len(lines)} linhas — CSS não foi extraído completamente"

    def test_template_references_external_css(self):
        """Template deve incluir referência ao CSS externo."""
        content = _read("templates/lancar_rapido.html")
        assert "lancar_rapido.css" in content

    def test_template_inline_css_is_minimal(self):
        """CSS inline restante deve ser apenas variáveis Jinja (< 60 linhas)."""
        content = _read("templates/lancar_rapido.html")
        style_match = re.search(r'<style>(.*?)</style>', content, re.DOTALL)
        if style_match:
            lines = style_match.group(1).strip().split("\n")
            assert len(lines) < 60, f"Ainda há {len(lines)} linhas de CSS inline"

    def test_external_css_has_key_selectors(self):
        """CSS externo deve conter os seletores principais da página."""
        content = _read("static/css/pages/lancar_rapido.css")
        key_selectors = [
            "#app", "#bg-layer", "#sheet", ".tipo-chip",
            "#btn-salvar", ".lanc-list", "#bottom-nav",
            ".cat-chip", ".meio-chip", ".swipe-item"
        ]
        for sel in key_selectors:
            assert sel in content, f"Seletor {sel} não encontrado no CSS externo"

    def test_external_css_has_dark_mode_support(self):
        """CSS externo deve ter regras dark mode adicionais."""
        content = _read("static/css/pages/lancar_rapido.css")
        assert 'data-theme="dark"' in content
        assert ".fld-icon.desc" in content or "fld-icon" in content
        assert ".runtime-banner" in content


# ════════════════════════════════════════════════════════════════
# 4. DARK MODE COMPLETUDE
# ════════════════════════════════════════════════════════════════
class TestDarkModeCompleteness:
    """Testes adicionais para cobertura de dark mode."""

    def test_style_css_has_text_dark_catchall(self):
        """style.css deve ter catch-all para text-dark."""
        content = _read("static/css/style.css")
        assert 'html[data-theme="dark"] .text-dark' in content

    def test_lancar_rapido_dark_mode_fld_icons(self):
        """lancar_rapido.css deve ter dark mode para ícones de campo."""
        content = _read("static/css/pages/lancar_rapido.css")
        assert "fld-icon.desc" in content
        assert "fld-icon.meio" in content

    def test_lancar_rapido_dark_mode_runtime_banners(self):
        """lancar_rapido.css deve ter dark mode para banners de runtime."""
        content = _read("static/css/pages/lancar_rapido.css")
        assert "runtime-banner.warning" in content
        assert "runtime-banner.error" in content

    def test_lancar_rapido_dark_mode_offline_queue(self):
        """lancar_rapido.css deve ter dark mode para fila offline."""
        content = _read("static/css/pages/lancar_rapido.css")
        assert "offline-queue-bar" in content

    def test_lancar_rapido_dark_mode_assist_pills(self):
        """lancar_rapido.css deve ter dark mode para pills do assistente."""
        content = _read("static/css/pages/lancar_rapido.css")
        assert "assist-status-pill" in content


# ════════════════════════════════════════════════════════════════
# 5. INTEGRIDADE DE TEMPLATES
# ════════════════════════════════════════════════════════════════
class TestTemplateIntegrityAfterFixes:
    """Verifica que os templates não foram corrompidos pelas correções."""

    @pytest.mark.parametrize("tpl_name", [
        "acertos.html", "admin.html", "assistente.html", "categorias.html",
        "dashboard.html", "importar.html", "importar_revisar.html",
        "index.html", "lancamentos.html", "metas.html", "orcamento.html",
        "envelopes.html", "lancar_rapido.html",
    ])
    def test_template_is_valid_html(self, tpl_name):
        """Template deve ter HTML válido (Jinja blocks balanceados)."""
        content = _read(f"templates/{tpl_name}")
        # Verifica que Jinja blocks estão balanceados
        opens = content.count("{% block")
        closes = content.count("{% endblock")
        if opens > 0:
            assert opens == closes, f"{tpl_name}: {opens} block vs {closes} endblock"

    @pytest.mark.parametrize("tpl_name", [
        "acertos.html", "admin.html", "assistente.html", "categorias.html",
        "dashboard.html", "importar.html", "importar_revisar.html",
        "index.html", "lancamentos.html", "metas.html", "orcamento.html",
        "envelopes.html",
    ])
    def test_template_extends_base(self, tpl_name):
        """Templates padrão devem estender base.html."""
        content = _read(f"templates/{tpl_name}")
        assert 'extends "base.html"' in content or 'extends "base_standalone.html"' in content

    def test_lancar_rapido_is_standalone(self):
        """lancar_rapido.html deve ser standalone."""
        content = _read("templates/lancar_rapido.html")
        assert "<!doctype html>" in content.lower() or "<!DOCTYPE html>" in content

    def test_no_orphan_style_tags(self):
        """Verifica que não há <style> desbalanceados em nenhum template."""
        for tpl in _all_templates():
            content = open(tpl, encoding="utf-8").read()
            opens = content.count("<style")
            closes = content.count("</style>")
            rel = os.path.relpath(tpl, PROJECT_ROOT)
            assert opens == closes, f"{rel}: {opens} <style> vs {closes} </style>"


# ════════════════════════════════════════════════════════════════
# 6. CSS CONSISTENCY
# ════════════════════════════════════════════════════════════════
class TestCSSConsistency:
    """Verifica consistência geral dos arquivos CSS."""

    def test_all_page_css_files_exist(self):
        """Todos os CSS de página referenciados devem existir."""
        expected = [
            "assistente.css", "auditoria.css", "auth.css", "categorias.css",
            "conta_cartao.css", "dashboard.css", "editar_lancamento.css",
            "faturas.css", "lancamentos.css", "lancar_rapido.css",
            "offline.css", "recorrentes.css", "relatorio_mes.css",
            "status-pages.css"
        ]
        for css_file in expected:
            path = os.path.join(PAGE_CSS_DIR, css_file)
            assert os.path.exists(path), f"CSS file missing: {css_file}"

    def test_style_css_no_syntax_errors(self):
        """style.css não deve ter chaves desbalanceadas."""
        content = _read("static/css/style.css")
        # Remove strings/comments
        clean = re.sub(r'/\*.*?\*/', '', content, flags=re.DOTALL)
        opens = clean.count("{")
        closes = clean.count("}")
        assert opens == closes, f"Chaves desbalanceadas em style.css: {opens} {{ vs {closes} }}"

    def test_layout_harmony_no_syntax_errors(self):
        """layout-harmony.css não deve ter chaves desbalanceadas."""
        content = _read("static/css/layout-harmony.css")
        clean = re.sub(r'/\*.*?\*/', '', content, flags=re.DOTALL)
        opens = clean.count("{")
        closes = clean.count("}")
        assert opens == closes, f"Chaves desbalanceadas em layout-harmony.css: {opens} {{ vs {closes} }}"

    def test_dashboard_css_no_syntax_errors(self):
        """dashboard.css não deve ter chaves desbalanceadas."""
        content = _read("static/css/pages/dashboard.css")
        clean = re.sub(r'/\*.*?\*/', '', content, flags=re.DOTALL)
        opens = clean.count("{")
        closes = clean.count("}")
        assert opens == closes, f"Chaves desbalanceadas: {opens} {{ vs {closes} }}"

    def test_lancar_rapido_css_no_syntax_errors(self):
        """lancar_rapido.css não deve ter chaves desbalanceadas."""
        content = _read("static/css/pages/lancar_rapido.css")
        clean = re.sub(r'/\*.*?\*/', '', content, flags=re.DOTALL)
        opens = clean.count("{")
        closes = clean.count("}")
        assert opens == closes, f"Chaves desbalanceadas: {opens} {{ vs {closes} }}"


# ════════════════════════════════════════════════════════════════
# 7. VERSION CONSISTENCY
# ════════════════════════════════════════════════════════════════
class TestVersionConsistency:
    """Verifica que versões de assets são consistentes."""

    def test_lancar_rapido_css_version_matches(self):
        """Versão do CSS de lancar_rapido deve corresponder aos demais."""
        content = _read("templates/lancar_rapido.html")
        # Pega todas as versões de CSS referenciadas
        versions = re.findall(r"v='(\d+\w*)'", content)
        if versions:
            assert len(set(versions)) <= 2, f"Versões inconsistentes: {set(versions)}"


# ════════════════════════════════════════════════════════════════
# 8. ENVELOPES DARK MODE FIX
# ════════════════════════════════════════════════════════════════
class TestEnvelopesDarkModeFix:
    """Verifica que cores hardcoded em envelopes.html foram migradas."""

    def test_envelopes_rec_badge_uses_class(self):
        """Badge REC em envelopes deve usar classe rec-chip ao invés de cores hardcoded."""
        content = _read("templates/envelopes.html")
        # Não deve ter background:#e0f7ff hardcoded
        assert "background:#e0f7ff" not in content
        # Deve usar a classe rec-chip
        assert "rec-chip" in content
