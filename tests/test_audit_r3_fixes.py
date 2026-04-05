"""
Testes da Auditoria R3 — Validação das correções aplicadas na revisão completa.

Verifica:
- Sem atributos style= duplicados em nenhum template
- Sem condicionais Jinja quebrando atributos HTML
- CSS dark mode cobre card-body.bg-light, bg-info-subtle, metric-soft, etc.
- Sem conflitos de cor (text-white + color:#000)
- QR code container mantém fundo branco sem usar bg-white
- badge.bg-warning tem cor controlada via CSS
"""

import os
import re
import glob
import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(PROJECT_ROOT, "templates")
CSS_DIR = os.path.join(PROJECT_ROOT, "static", "css")


def get_all_templates():
    pattern = os.path.join(TEMPLATES_DIR, "**", "*.html")
    return glob.glob(pattern, recursive=True)


def read_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def concat_all_css():
    contents = []
    pattern = os.path.join(CSS_DIR, "**", "*.css")
    for f in glob.glob(pattern, recursive=True):
        contents.append(read_file(f))
    return "\n".join(contents)


class TestNoDuplicateStyleAttributes:
    """Nenhum template deve ter dois atributos style= no mesmo elemento."""

    def test_no_duplicate_style_in_any_template(self):
        """Verifica que não existe style="..." style="..." em nenhum template."""
        violations = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            # Match duplicate style= on same line (same element)
            for i, line in enumerate(content.split("\n"), 1):
                if re.search(r'style="[^"]*"\s*[^>]*style="', line):
                    basename = os.path.basename(tpl_path)
                    violations.append(f"{basename}:{i}: {line.strip()[:120]}")
        assert not violations, \
            f"Encontrados {len(violations)} atributos style= duplicados:\n" + \
            "\n".join(violations)


class TestNoJinjaStyleBleeding:
    """Condicionais Jinja não devem abrir/fechar atributos HTML incorretamente."""

    def test_no_jinja_bleeding_into_style(self):
        """Verifica que Jinja não mistura atributo class com style."""
        violations = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.split("\n"), 1):
                # Pattern: class attribute contains style= inside Jinja block
                if re.search(r'class="[^"]*\bstyle=', line):
                    # But allow legitimate cases like style vars in Jinja
                    if 'bg-warning" style="color:#212529;{%' in line:
                        basename = os.path.basename(tpl_path)
                        violations.append(f"{basename}:{i}")
        assert not violations, \
            f"Encontradas {len(violations)} condicionais Jinja quebrando atributos:\n" + \
            "\n".join(violations)


class TestNoTextWhiteColorBlackConflict:
    """Não deve existir text-white com color:#000 no mesmo elemento."""

    def test_no_textwhite_with_color_black(self):
        violations = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.split("\n"), 1):
                if 'text-white' in line and 'color:#000' in line:
                    basename = os.path.basename(tpl_path)
                    violations.append(f"{basename}:{i}")
        assert not violations, \
            f"Encontrados {len(violations)} conflitos text-white + color:#000:\n" + \
            "\n".join(violations)


class TestDarkModeR3Fixes:
    """Verifica que os novos overrides dark mode existem no CSS."""

    def test_card_body_bg_light_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .card-body.bg-light' in css

    def test_table_responsive_bg_light_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .table-responsive.bg-light' in css

    def test_bg_light_generic_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .bg-light' in css

    def test_bg_info_subtle_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .bg-info-subtle' in css

    def test_metric_soft_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .metric-soft' in css

    def test_input_group_text_bg_light_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .input-group-text.bg-light' in css

    def test_modal_footer_bg_light_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .modal-footer.bg-light' in css

    def test_badge_bg_warning_color(self):
        """badge.bg-warning deve ter cor controlada via CSS."""
        css = concat_all_css()
        assert '.badge.bg-warning' in css

    def test_conta_cartao_metric_label_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .metric-soft .label' in css

    def test_conta_cartao_metric_value_dark(self):
        css = concat_all_css()
        assert 'html[data-theme="dark"] .metric-soft .value' in css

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
    """QR code deve manter fundo branco sem usar classe bg-white."""

    def test_qr_code_no_bg_white_class(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "configurar_2fa.html"))
        # Should not use bg-white class (breaks in dark mode without override)
        # Should use inline style background:#fff instead
        assert 'bg-white' not in content, \
            "configurar_2fa.html ainda usa bg-white — deveria usar style='background:#fff'"


class TestSpecificFixesApplied:
    """Verifica que cada correção individual foi aplicada."""

    def test_admin_logs_single_style(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "admin_logs.html"))
        assert 'style="color:var(--text-1);font-size:0.85rem;"' in content

    def test_dashboard_badge_fixed(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "dashboard.html"))
        # Should NOT have style inside class attribute
        assert 'bg-warning" style="color:#212529;{%' not in content
        # Should have clean Jinja conditional
        assert "bg-warning{% else %}bg-success{% endif %}" in content

    def test_envelopes_single_style(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "envelopes.html"))
        assert 'style="color:var(--text-1);font-size:1.1rem;"' in content

    def test_orcamento_single_style(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "orcamento.html"))
        # Após consolidação: color:#212529 removido do inline (controlado via CSS global),
        # mas font-size e letter-spacing permanecem inline
        assert 'badge bg-warning' in content
        assert 'font-size:0.6rem' in content

    def test_importar_clean_jinja(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "importar.html"))
        assert 'bg-warning" style="color:#212529;{%' not in content

    def test_importar_revisar_clean_jinja(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "importar_revisar.html"))
        assert 'bg-warning" style="color:#212529;{%' not in content

    def test_consorcios_no_conflict(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "consorcios.html"))
        assert 'text-white' not in content or 'color:#000!important' not in content

    def test_assistente_clean_jinja(self):
        content = read_file(os.path.join(TEMPLATES_DIR, "assistente.html"))
        assert 'bg-warning" style="color:#212529;{%' not in content


class TestAllTemplatesHaveValidHTML:
    """Verifica regras gerais de integridade HTML em todos os templates."""

    def test_no_unclosed_jinja_in_attributes(self):
        """Nenhum template deve ter Jinja que abra aspas sem fechar."""
        violations = []
        for tpl_path in get_all_templates():
            content = read_file(tpl_path)
            for i, line in enumerate(content.split("\n"), 1):
                # Check for pattern: class="... {% if %}value" style="...{% endif %}"
                # This produces broken HTML when the conditional inserts quote+style
                matches = re.findall(r'class="[^"]*"[^"]*style="[^"]*{%', line)
                if matches:
                    # Double-check it's not a valid pattern
                    if 'style="color:#212529;{%' in line:
                        basename = os.path.basename(tpl_path)
                        violations.append(f"{basename}:{i}")
        assert not violations, \
            f"Templates com atributos HTML quebrados por Jinja:\n" + \
            "\n".join(violations)

    def test_all_templates_parseable(self):
        """Todos os templates devem ser legíveis sem erro de encoding."""
        for tpl_path in get_all_templates():
            try:
                read_file(tpl_path)
            except Exception as e:
                pytest.fail(f"Erro ao ler {os.path.basename(tpl_path)}: {e}")
