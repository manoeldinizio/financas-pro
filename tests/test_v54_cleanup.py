"""
Testes de validação das correções v54 (cleanup):
1. Migração bg-light → fp-surface
2. Remoção de comentários BUG-*/FIX-*
3. Consolidação de badges bg-warning (remoção de inline color:#212529)
"""

import os
import re
import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(PROJECT_ROOT, "templates")
STATIC_DIR = os.path.join(PROJECT_ROOT, "static")
BLUEPRINTS_DIR = os.path.join(PROJECT_ROOT, "blueprints")


def _read(relpath):
    with open(os.path.join(PROJECT_ROOT, relpath), "r", encoding="utf-8") as f:
        return f.read()


def _all_templates():
    """Retorna todos os arquivos .html de templates/."""
    result = []
    for root, dirs, files in os.walk(TEMPLATES_DIR):
        for fname in files:
            if fname.endswith(".html"):
                result.append(os.path.join(root, fname))
    return result


def _all_css_files():
    """Retorna todos os arquivos .css de static/."""
    result = []
    for root, dirs, files in os.walk(STATIC_DIR):
        for fname in files:
            if fname.endswith(".css"):
                result.append(os.path.join(root, fname))
    return result


def _all_python_files():
    """Retorna todos os .py relevantes."""
    result = []
    for fname in os.listdir(PROJECT_ROOT):
        if fname.endswith(".py") and fname != "fix_all.py":
            result.append(os.path.join(PROJECT_ROOT, fname))
    for fname in os.listdir(BLUEPRINTS_DIR):
        if fname.endswith(".py"):
            result.append(os.path.join(BLUEPRINTS_DIR, fname))
    return result


# ═══════════════════════════════════════════════════════════════
# 1. MIGRAÇÃO bg-light → fp-surface
# ═══════════════════════════════════════════════════════════════

class TestBgLightMigration:
    """Valida que bg-light foi migrado para fp-surface nos templates."""

    def test_no_pure_bg_light_in_templates(self):
        """Nenhum template deve conter 'bg-light' (exceto text-bg-light)."""
        violations = []
        for filepath in _all_templates():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "bg-light" in line and "text-bg-light" not in line:
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"bg-light encontrado em {len(violations)} linhas: {violations[:10]}"

    def test_text_bg_light_preserved(self):
        """text-bg-light (Bootstrap utility) deve permanecer intacto."""
        count = 0
        for filepath in _all_templates():
            content = open(filepath, "r", encoding="utf-8").read()
            count += content.count("text-bg-light")
        assert count > 0, "text-bg-light deve existir em pelo menos um template"

    def test_fp_surface_present_in_templates(self):
        """fp-surface deve estar presente em múltiplos templates após migração."""
        count = 0
        files_with_fp_surface = set()
        for filepath in _all_templates():
            content = open(filepath, "r", encoding="utf-8").read()
            if "fp-surface" in content:
                files_with_fp_surface.add(os.path.basename(filepath))
                count += content.count("fp-surface")
        assert count >= 50, f"Esperados >=50 usos de fp-surface, encontrados {count}"
        assert len(files_with_fp_surface) >= 10, f"Esperados >=10 templates com fp-surface, encontrados {len(files_with_fp_surface)}"

    def test_fp_surface_css_class_defined(self):
        """CSS deve ter a definição da classe .fp-surface."""
        css = _read("static/css/style.css")
        assert ".fp-surface" in css
        assert "var(--surface)" in css

    def test_specific_templates_migrated(self):
        """Templates críticos devem usar fp-surface em vez de bg-light."""
        for tname in ["acertos.html", "admin.html", "assistente.html",
                       "auditoria.html", "categorias.html", "envelopes.html",
                       "importar.html"]:
            content = _read(f"templates/{tname}")
            assert "fp-surface" in content, f"{tname} deve conter fp-surface"
            # Verificar que bg-light não está presente (exceto text-bg-light)
            lines_with_bg_light = [
                l for l in content.split("\n")
                if "bg-light" in l and "text-bg-light" not in l
            ]
            assert not lines_with_bg_light, f"{tname} ainda tem bg-light: {lines_with_bg_light[:3]}"


# ═══════════════════════════════════════════════════════════════
# 2. REMOÇÃO DE COMENTÁRIOS BUG-*/FIX-*
# ═══════════════════════════════════════════════════════════════

class TestBugFixCommentsRemoved:
    """Valida que comentários BUG-*/FIX-* foram limpos."""

    def test_no_bug_fix_comments_in_templates(self):
        """Templates não devem conter comentários BUG-NNN FIX ou FIX-BUG-NN."""
        violations = []
        for filepath in _all_templates():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    # Verifica padrões de comentário antigos
                    if re.search(r'<!--\s*BUG-\d+\s+FIX\s*-->', line):
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
                    if re.search(r'/\*\s*BUG-\d+\s+FIX\s*\*/', line):
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
                    if re.search(r'/\*\s*FIX-BUG-\d+\s*\*/', line):
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"Comentários BUG/FIX em templates: {violations}"

    def test_no_fix_prefix_in_css_comments(self):
        """CSS não deve conter prefixos FIX-XXX-NN: nos comentários."""
        violations = []
        for filepath in _all_css_files():
            content = open(filepath, "r", encoding="utf-8").read()
            matches = re.findall(r'/\*\s*FIX-[\w-]+:', content)
            if matches:
                fname = os.path.relpath(filepath, PROJECT_ROOT)
                violations.extend([f"{fname}: {m}" for m in matches[:5]])
        assert not violations, f"Prefixos FIX-* em CSS: {violations}"

    def test_no_bug_prefix_in_python_comments(self):
        """Python não deve conter comentários # BUG-XXX FIX:."""
        violations = []
        for filepath in _all_python_files():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if re.search(r'#\s*BUG-[\w-]+\s+FIX:', line):
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
                    if re.search(r'#\s*FIX\s+BUG-[\w-]+:', line):
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"Comentários BUG/FIX em Python: {violations}"

    def test_css_rules_preserved_after_comment_cleanup(self):
        """Regras CSS essenciais devem permanecer intactas após limpeza."""
        css = _read("static/css/style.css")
        # Dark mode rules
        assert "html[data-theme=\"dark\"]" in css
        assert ".trend-neutral" in css
        assert ".kpi-saldo" in css
        assert ".kpi-skeleton" in css
        # Layout classes
        assert ".fp-surface" in css
        assert ".fab-lancamento" in css
        assert ".form-section" in css
        assert ".table-section-card" in css

    def test_python_logic_preserved_after_comment_cleanup(self):
        """Lógica Python essencial deve permanecer após limpeza de comentários."""
        # auth.py / admin.py - verificar que lógica de is_admin permanece
        admin = _read("blueprints/admin.py")
        assert "is_admin" in admin
        # contas.py - verificar lógica de transferência
        contas = _read("blueprints/contas.py")
        assert "valor <= 0" in contas or "Transferência" in contas
        # lancamentos.py - verificar lógica de edição
        lancamentos = _read("blueprints/lancamentos.py")
        assert "ano_mes_fatura" in lancamentos


# ═══════════════════════════════════════════════════════════════
# 3. CONSOLIDAÇÃO DE BADGES bg-warning
# ═══════════════════════════════════════════════════════════════

class TestBgWarningConsolidation:
    """Valida remoção de inline color:#212529 de badges bg-warning."""

    def test_no_inline_212529_on_bg_warning_badges(self):
        """Badges com bg-warning não devem ter style='color:#212529' inline."""
        violations = []
        for filepath in _all_templates():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "bg-warning" in line and "#212529" in line:
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"Inline #212529 em bg-warning: {violations}"

    def test_no_inline_212529_on_btn_warning(self):
        """Botões btn-warning não devem ter style='color:#212529' inline."""
        violations = []
        for filepath in _all_templates():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "btn-warning" in line and "#212529" in line:
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"Inline #212529 em btn-warning: {violations}"

    def test_css_global_rule_handles_bg_warning(self):
        """CSS global deve ter regra .badge.bg-warning { color: #212529 }."""
        css = _read("static/css/style.css")
        assert ".badge.bg-warning" in css
        assert "#212529" in css

    def test_css_global_rule_handles_btn_warning(self):
        """CSS global deve ter regra .btn-warning { color: #212529 }."""
        css = _read("static/css/style.css")
        assert ".btn-warning" in css

    def test_specific_files_cleaned(self):
        """Arquivos específicos mencionados no task devem estar limpos."""
        # importar.html:171, metas.html:134,136, acertos.html:100,313
        for tname in ["importar.html", "metas.html", "acertos.html"]:
            content = _read(f"templates/{tname}")
            lines_with_issue = [
                (i+1, l.strip()) for i, l in enumerate(content.split("\n"))
                if "bg-warning" in l and "color:#212529" in l
            ]
            assert not lines_with_issue, f"{tname} still has inline #212529: {lines_with_issue}"


# ═══════════════════════════════════════════════════════════════
# 4. INTEGRIDADE GERAL PÓS-CORREÇÕES
# ═══════════════════════════════════════════════════════════════

class TestPostCleanupIntegrity:
    """Verifica que o cleanup não causou efeitos colaterais."""

    def test_all_templates_parseable(self):
        """Todos os templates devem ser parseable (sem tags HTML quebradas)."""
        for filepath in _all_templates():
            content = open(filepath, "r", encoding="utf-8").read()
            # Verificar balanceamento básico de tags
            opens = content.count("<div")
            closes = content.count("</div>")
            # Tolerar pequena diferença por causa de Jinja conditionals
            diff = abs(opens - closes)
            fname = os.path.basename(filepath)
            assert diff < 5, f"{fname}: div open={opens} close={closes} (diff={diff})"

    def test_no_empty_style_attributes(self):
        """Não deve haver style='' vazio após remoção de inline styles."""
        violations = []
        for filepath in _all_templates():
            with open(filepath, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if 'style=""' in line:
                        violations.append(f"{os.path.relpath(filepath, PROJECT_ROOT)}:{i}")
        assert not violations, f"style='' vazio encontrado: {violations}"

    def test_css_valid_braces(self):
        """CSS deve ter chaves balanceadas."""
        for filepath in _all_css_files():
            content = open(filepath, "r", encoding="utf-8").read()
            # Remover strings entre aspas e comentários
            cleaned = re.sub(r'/\*.*?\*/', '', content, flags=re.DOTALL)
            opens = cleaned.count("{")
            closes = cleaned.count("}")
            fname = os.path.relpath(filepath, PROJECT_ROOT)
            assert opens == closes, f"{fname}: {{ ={opens} }} ={closes}"

    def test_no_fp_surface_in_text_bg_position(self):
        """fp-surface não deve aparecer em contextos onde text-bg-* seria esperado (erro de replace)."""
        for filepath in _all_templates():
            content = open(filepath, "r", encoding="utf-8").read()
            # Verificar que não substituímos text-bg-light por text-fp-surface
            assert "text-fp-surface" not in content, f"{os.path.basename(filepath)} has text-fp-surface"

    def test_jinja_blocks_intact(self):
        """Blocos Jinja2 essenciais devem permanecer intactos."""
        for filepath in _all_templates():
            content = open(filepath, "r", encoding="utf-8").read()
            fname = os.path.basename(filepath)
            # Skip includes and partials
            if fname.startswith("includes/") or "/includes/" in filepath:
                continue
            # Main templates should have extends or be standalone
            if fname in ("base.html", "base_standalone.html"):
                assert "<!DOCTYPE" in content or "doctype" in content.lower(), \
                    f"{fname} deve ter DOCTYPE"
            elif fname not in ("403.html", "404.html", "429.html", "500.html"):
                # Regular pages should extend base
                has_extends = "{% extends" in content
                has_doctype = "<!DOCTYPE" in content or "<!doctype" in content
                assert has_extends or has_doctype, \
                    f"{fname} deve ter extends ou DOCTYPE"
