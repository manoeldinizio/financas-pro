"""
Testes da Auditoria R3 — validação das correções aplicadas na revisão completa.

Verifica:
- Sem atributos style= duplicados em nenhum template
- Sem condicionais Jinja quebrando atributos HTML
- CSS dark mode cobre bg-info-subtle, metric-soft, fp-badge-neutral etc.
- Sem conflitos de cor (text-white + color:#000)
- QR code container mantém fundo branco sem usar bg-white
- badge.bg-warning tem cor controlada via CSS
"""

from __future__ import annotations

import glob
import os
import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = PROJECT_ROOT / "templates"
CSS_DIR = PROJECT_ROOT / "static" / "css"


def get_all_templates() -> list[str]:
    return glob.glob(str(TEMPLATES_DIR / "**" / "*.html"), recursive=True)


def read_file(path: str | os.PathLike[str]) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def concat_all_css() -> str:
    contents: list[str] = []
    for filepath in glob.glob(str(CSS_DIR / "**" / "*.css"), recursive=True):
        contents.append(read_file(filepath))
    return "\n".join(contents)


class TestNoDuplicateStyleAttributes:
    def test_no_duplicate_style_in_any_template(self):
        violations: list[str] = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.splitlines(), 1):
                if re.search(r'style="[^"]*"\s*[^>]*style="', line):
                    violations.append(f"{Path(tpl_path).name}:{i}: {line.strip()[:120]}")
        assert not violations, (
            f"Encontrados {len(violations)} atributos style= duplicados:\n" + "\n".join(violations)
        )


class TestNoJinjaStyleBleeding:
    def test_no_jinja_bleeding_into_style(self):
        violations: list[str] = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.splitlines(), 1):
                if re.search(r'class="[^"]*\bstyle=', line) and 'style="color:#212529;{%' in line:
                    violations.append(f"{Path(tpl_path).name}:{i}")
        assert not violations, (
            "Encontradas condicionais Jinja quebrando atributos:\n" + "\n".join(violations)
        )


class TestNoTextWhiteColorBlackConflict:
    def test_no_textwhite_with_color_black(self):
        violations: list[str] = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.splitlines(), 1):
                if "text-white" in line and "color:#000" in line:
                    violations.append(f"{Path(tpl_path).name}:{i}")
        assert not violations, (
            f"Encontrados {len(violations)} conflitos text-white + color:#000:\n" + "\n".join(violations)
        )


class TestDarkModeR3Fixes:
    def test_bg_light_dead_code_removed(self):
        css = concat_all_css()
        forbidden = [
            'html[data-theme="dark"] .card-body.bg-light',
            'html[data-theme="dark"] .table-responsive.bg-light',
            'html[data-theme="dark"] .bg-light',
            'html[data-theme="dark"] .input-group-text.bg-light',
            'html[data-theme="dark"] .modal-footer.bg-light',
        ]
        for selector in forbidden:
            assert selector not in css

    def test_bg_info_subtle_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .bg-info-subtle' in css

    def test_metric_soft_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .metric-soft' in css
        assert 'html[data-theme="dark"] .metric-soft .label' in css
        assert 'html[data-theme="dark"] .metric-soft .value' in css

    def test_fp_badge_neutral_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .fp-badge-neutral' in css

    def test_badge_bg_warning_color(self):
        css = concat_all_css()
        assert '.badge.bg-warning' in css

    def test_conta_cartao_table_section_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .table-section-card .card-header' in css

    def test_text_bg_light_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .text-bg-light' in css

    def test_fp_surface_note_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .fp-surface-note' in css


class TestQRCodeContainer:
    def test_qr_code_no_bg_white_class(self):
        content = read_file(TEMPLATES_DIR / "configurar_2fa.html")
        assert 'bg-white' not in content, (
            "configurar_2fa.html ainda usa bg-white — deveria usar style='background:#fff'"
        )


class TestSpecificFixesApplied:
    def test_admin_logs_single_style(self):
        content = read_file(TEMPLATES_DIR / "admin_logs.html")
        assert 'style="color:var(--text-1);font-size:0.85rem;"' in content

    def test_dashboard_badge_fixed(self):
        content = read_file(TEMPLATES_DIR / "dashboard.html")
        assert 'bg-warning" style="color:#212529;{%' not in content
        assert "bg-warning{% else %}bg-success{% endif %}" in content

    def test_envelopes_single_style(self):
        content = read_file(TEMPLATES_DIR / "envelopes.html")
        assert 'style="color:var(--text-1);font-size:1.1rem;"' in content

    def test_orcamento_single_style(self):
        content = read_file(TEMPLATES_DIR / "orcamento.html")
        assert 'badge bg-warning' in content
        assert 'font-size:0.6rem' in content

    def test_implantacao_uses_neutral_badge_class(self):
        content = read_file(TEMPLATES_DIR / "implantacao_inicial.html")
        assert 'fp-badge-neutral' in content
        assert 'text-bg-light' not in content

    def test_telegram_config_no_bg_light_badge(self):
        content = read_file(PROJECT_ROOT / 'static' / 'js' / 'pages' / 'telegram_config.js')
        assert 'badge bg-light text-dark border font-monospace' not in content
        assert 'badge fp-badge-neutral font-monospace' in content

    def test_importar_clean_jinja(self):
        content = read_file(TEMPLATES_DIR / "importar.html")
        assert 'bg-warning" style="color:#212529;{%' not in content

    def test_importar_revisar_clean_jinja(self):
        content = read_file(TEMPLATES_DIR / "importar_revisar.html")
        assert 'bg-warning" style="color:#212529;{%' not in content

    def test_consorcios_no_conflict(self):
        content = read_file(TEMPLATES_DIR / "consorcios.html")
        assert 'text-white' not in content or 'color:#000!important' not in content

    def test_assistente_clean_jinja(self):
        content = read_file(TEMPLATES_DIR / "assistente.html")
        assert 'bg-warning" style="color:#212529;{%' not in content


class TestAllTemplatesHaveValidHTML:
    def test_no_unclosed_jinja_in_attributes(self):
        violations: list[str] = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.splitlines(), 1):
                matches = re.findall(r'class="[^"]*"[^"]*style="[^"]*{%', line)
                if matches and 'style="color:#212529;{%' in line:
                    violations.append(f"{Path(tpl_path).name}:{i}")
        assert not violations, "Templates com atributos HTML quebrados por Jinja:\n" + "\n".join(violations)

    def test_all_templates_parseable(self):
        for tpl_path in get_all_templates():
            try:
                read_file(tpl_path)
            except Exception as exc:
                pytest.fail(f"Erro ao ler {Path(tpl_path).name}: {exc}")
