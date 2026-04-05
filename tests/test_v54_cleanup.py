"""
Testes de validação das correções v54 (cleanup):
1. Migração bg-light -> fp-surface / neutral badges
2. Padronização dos comentários de bugfix
3. Consolidação de badges bg-warning
"""

from __future__ import annotations

import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = PROJECT_ROOT / "templates"
STATIC_DIR = PROJECT_ROOT / "static"
BLUEPRINTS_DIR = PROJECT_ROOT / "blueprints"


def _read(relpath: str) -> str:
    return (PROJECT_ROOT / relpath).read_text(encoding="utf-8")


def _all_templates() -> list[Path]:
    return sorted(TEMPLATES_DIR.rglob("*.html"))


def _all_css_files() -> list[Path]:
    return sorted(STATIC_DIR.rglob("*.css"))


def _all_runtime_markup_sources() -> list[Path]:
    paths = list(_all_templates())
    paths.extend(sorted((STATIC_DIR / "js").rglob("*.js")))
    return paths


def _all_python_files() -> list[Path]:
    files = [p for p in PROJECT_ROOT.glob("*.py") if p.name != "fix_all.py"]
    files.extend(sorted(BLUEPRINTS_DIR.glob("*.py")))
    return sorted(files)


class TestBgLightMigration:
    """Valida que bg-light foi migrado para classes theme-aware."""

    def test_no_pure_bg_light_in_runtime_markup(self):
        violations: list[str] = []
        for filepath in _all_runtime_markup_sources():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "bg-light" in line and "text-bg-light" not in line:
                        rel = filepath.relative_to(PROJECT_ROOT)
                        violations.append(f"{rel}:{i}")
        assert not violations, f"bg-light encontrado em {len(violations)} linhas: {violations[:10]}"

    def test_text_bg_light_preserved_outside_implantacao(self):
        count = 0
        for filepath in _all_templates():
            content = filepath.read_text(encoding="utf-8")
            if filepath.name != "implantacao_inicial.html":
                count += content.count("text-bg-light")
        assert count > 0, "text-bg-light deve permanecer fora da implantação inicial"

    def test_implantacao_uses_neutral_badge_class(self):
        content = _read("templates/implantacao_inicial.html")
        assert "text-bg-light" not in content
        assert content.count("fp-badge-neutral") >= 10

    def test_fp_surface_present_in_templates(self):
        count = 0
        files_with_fp_surface = set()
        for filepath in _all_templates():
            content = filepath.read_text(encoding="utf-8")
            if "fp-surface" in content:
                files_with_fp_surface.add(filepath.name)
                count += content.count("fp-surface")
        assert count >= 50, f"Esperados >=50 usos de fp-surface, encontrados {count}"
        assert len(files_with_fp_surface) >= 10, (
            f"Esperados >=10 templates com fp-surface, encontrados {len(files_with_fp_surface)}"
        )

    def test_fp_surface_css_class_defined(self):
        css = _read("static/css/style.css")
        assert ".fp-surface" in css
        assert ".fp-badge-neutral" in css
        assert "var(--surface)" in css

    def test_specific_templates_migrated(self):
        for tname in [
            "acertos.html",
            "admin.html",
            "assistente.html",
            "auditoria.html",
            "categorias.html",
            "envelopes.html",
            "importar.html",
        ]:
            content = _read(f"templates/{tname}")
            assert "fp-surface" in content, f"{tname} deve conter fp-surface"
            lines_with_bg_light = [
                line
                for line in content.splitlines()
                if "bg-light" in line and "text-bg-light" not in line
            ]
            assert not lines_with_bg_light, f"{tname} ainda tem bg-light: {lines_with_bg_light[:3]}"

    def test_dead_dark_mode_bg_light_overrides_removed(self):
        css = _read("static/css/style.css")
        forbidden = [
            'html[data-theme="dark"] .bg-light',
            'html[data-theme="dark"] .card-body.bg-light',
            'html[data-theme="dark"] .table-responsive.bg-light',
            'html[data-theme="dark"] .input-group-text.bg-light',
            'html[data-theme="dark"] .modal-footer.bg-light',
            'html[data-theme="dark"] .rounded-pill.bg-light',
            'html[data-theme="dark"] .badge.bg-light',
        ]
        for selector in forbidden:
            assert selector not in css, f"Selector legado ainda presente: {selector}"


class TestBugFixCommentsStandardized:
    """Valida que os comentários úteis foram padronizados."""

    def test_no_bug_fix_tracking_comments_in_templates(self):
        violations: list[str] = []
        for filepath in _all_templates():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if re.search(r"<!--\s*BUG-\d+\s+FIX\s*-->", line):
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
                    if re.search(r"/\*\s*BUG-\d+\s+FIX\s*\*/", line):
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
                    if re.search(r"/\*\s*FIX-BUG-\d+\s*\*/", line):
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
        assert not violations, f"Comentários BUG/FIX em templates: {violations}"

    def test_bugfix_prefix_is_standardized(self):
        violations: list[str] = []
        for filepath in _all_python_files() + [PROJECT_ROOT / "static" / "css" / "style.css"]:
            text = filepath.read_text(encoding="utf-8")
            legacy_prefixes = ["BUG" + "FIX:", "🐛 BUG" + "FIX:"]
            if any(prefix in text for prefix in legacy_prefixes):
                violations.append(str(filepath.relative_to(PROJECT_ROOT)))
        assert not violations, f"Prefixo antigo BUGFIX ainda presente: {violations}"

    def test_no_fix_prefix_in_css_comments(self):
        violations: list[str] = []
        for filepath in _all_css_files():
            content = filepath.read_text(encoding="utf-8")
            matches = re.findall(r"/\*\s*FIX-[\w-]+:", content)
            if matches:
                violations.extend([f"{filepath.relative_to(PROJECT_ROOT)}: {m}" for m in matches[:5]])
        assert not violations, f"Prefixos FIX-* em CSS: {violations}"

    def test_no_bug_prefix_in_python_comments(self):
        violations: list[str] = []
        for filepath in _all_python_files():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if re.search(r"#\s*BUG-[\w-]+\s+FIX:", line):
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
                    if re.search(r"#\s*FIX\s+BUG-[\w-]+:", line):
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
        assert not violations, f"Comentários BUG/FIX em Python: {violations}"

    def test_css_rules_preserved_after_comment_cleanup(self):
        css = _read("static/css/style.css")
        assert 'html[data-theme="dark"]' in css
        assert ".trend-neutral" in css
        assert ".kpi-saldo" in css
        assert ".kpi-skeleton" in css
        assert ".fp-surface" in css
        assert ".fp-badge-neutral" in css
        assert ".fab-lancamento" in css
        assert ".form-section" in css
        assert ".table-section-card" in css

    def test_python_logic_preserved_after_comment_cleanup(self):
        admin = _read("blueprints/admin.py")
        contas = _read("blueprints/contas.py")
        lancamentos = _read("blueprints/lancamentos.py")
        assert "is_admin" in admin
        assert "valor <= 0" in contas or "Transferência" in contas
        assert "ano_mes_fatura" in lancamentos


class TestBgWarningConsolidation:
    """Valida remoção de inline color:#212529 de badges bg-warning."""

    def test_no_inline_212529_on_bg_warning_badges(self):
        violations: list[str] = []
        for filepath in _all_templates():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "bg-warning" in line and "#212529" in line:
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
        assert not violations, f"Inline #212529 em bg-warning: {violations}"

    def test_no_inline_212529_on_btn_warning(self):
        violations: list[str] = []
        for filepath in _all_templates():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if "btn-warning" in line and "#212529" in line:
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
        assert not violations, f"Inline #212529 em btn-warning: {violations}"

    def test_css_global_rule_handles_bg_warning(self):
        css = _read("static/css/style.css")
        assert ".badge.bg-warning" in css
        assert "#212529" in css

    def test_css_global_rule_handles_btn_warning(self):
        css = _read("static/css/style.css")
        assert ".btn-warning" in css

    def test_specific_files_cleaned(self):
        for tname in ["importar.html", "metas.html", "acertos.html"]:
            content = _read(f"templates/{tname}")
            lines_with_issue = [
                (i + 1, line.strip())
                for i, line in enumerate(content.splitlines())
                if "bg-warning" in line and "color:#212529" in line
            ]
            assert not lines_with_issue, f"{tname} still has inline #212529: {lines_with_issue}"


class TestPostCleanupIntegrity:
    """Verifica que o cleanup não causou efeitos colaterais."""

    def test_all_templates_parseable(self):
        for filepath in _all_templates():
            content = filepath.read_text(encoding="utf-8")
            opens = content.count("<div")
            closes = content.count("</div>")
            diff = abs(opens - closes)
            assert diff < 5, f"{filepath.name}: div open={opens} close={closes} (diff={diff})"

    def test_no_empty_style_attributes(self):
        violations: list[str] = []
        for filepath in _all_templates():
            with filepath.open(encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if 'style=""' in line:
                        violations.append(f"{filepath.relative_to(PROJECT_ROOT)}:{i}")
        assert not violations, f"style='' vazio encontrado: {violations}"

    def test_css_valid_braces(self):
        for filepath in _all_css_files():
            content = filepath.read_text(encoding="utf-8")
            cleaned = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
            opens = cleaned.count("{")
            closes = cleaned.count("}")
            assert opens == closes, f"{filepath.relative_to(PROJECT_ROOT)}: {{={opens} }}={closes}"

    def test_no_fp_surface_in_text_bg_position(self):
        for filepath in _all_templates():
            content = filepath.read_text(encoding="utf-8")
            assert "text-fp-surface" not in content, f"{filepath.name} has text-fp-surface"

    def test_jinja_blocks_intact(self):
        for filepath in _all_templates():
            content = filepath.read_text(encoding="utf-8")
            fname = filepath.name
            if "/includes/" in str(filepath):
                continue
            if fname in ("base.html", "base_standalone.html"):
                assert "<!DOCTYPE" in content or "doctype" in content.lower(), f"{fname} deve ter DOCTYPE"
            elif fname not in ("403.html", "404.html", "429.html", "500.html"):
                has_extends = "{% extends" in content
                has_doctype = "<!DOCTYPE" in content or "<!doctype" in content
                assert has_extends or has_doctype, f"{fname} deve ter extends ou DOCTYPE"
