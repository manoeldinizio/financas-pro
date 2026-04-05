"""Auditoria de contraste WCAG para badges e métricas críticas."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STYLE_CSS = PROJECT_ROOT / "static" / "css" / "style.css"
CSS_DIR = PROJECT_ROOT / "static" / "css"


def _luminance(hex_color: str) -> float:
    hex_color = hex_color.lstrip("#")
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (0, 2, 4)]

    def _channel(value: float) -> float:
        if value <= 0.03928:
            return value / 12.92
        return ((value + 0.055) / 1.055) ** 2.4

    r, g, b = (_channel(channel) for channel in channels)
    return (0.2126 * r) + (0.7152 * g) + (0.0722 * b)


def _contrast_ratio(foreground: str, background: str) -> float:
    l1 = _luminance(foreground)
    l2 = _luminance(background)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _extract_block(css: str, selector: str) -> str:
    pattern = rf"{re.escape(selector)}\s*{{(.*?)}}"
    match = re.search(pattern, css, flags=re.DOTALL)
    assert match, f"Bloco não encontrado: {selector}"
    return match.group(1)


def _extract_hex_var(block: str, var_name: str) -> str:
    pattern = rf"{re.escape(var_name)}:\s*(#[0-9A-Fa-f]{{6}})"
    match = re.search(pattern, block)
    assert match, f"Variável não encontrada: {var_name}"
    return match.group(1)


def test_light_theme_semantic_text_contrast():
    css = STYLE_CSS.read_text(encoding="utf-8")
    root_block = _extract_block(css, ":root")
    background = "#FFFFFF"

    for var_name in ["--receita", "--despesa", "--pendente", "--warning", "--text-2"]:
        color = _extract_hex_var(root_block, var_name)
        assert _contrast_ratio(color, background) >= 4.5, (
            f"{var_name} sem contraste suficiente no light theme: {color}"
        )


def test_dark_theme_semantic_text_contrast():
    css = STYLE_CSS.read_text(encoding="utf-8")
    dark_block = _extract_block(css, 'html[data-theme="dark"]')
    surface = _extract_hex_var(dark_block, "--surface")

    for var_name in ["--receita", "--despesa", "--pendente", "--warning", "--info", "--text-2"]:
        color = _extract_hex_var(dark_block, var_name)
        assert _contrast_ratio(color, surface) >= 4.5, (
            f"{var_name} sem contraste suficiente no dark theme: {color}"
        )


def test_neutral_badge_and_metric_classes_exist():
    css = "\n".join(path.read_text(encoding="utf-8") for path in CSS_DIR.rglob("*.css"))
    assert ".fp-badge-neutral" in css
    assert ".metric-soft .label" in css
    assert ".metric-soft .sub" in css
