"""Static checks of the browser files: no HTML parsing of data, nothing external, no inline code."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def test_js_never_parses_html():
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                "DOMParser", "createContextualFragment", "setTimeout(\"", "setInterval(\""):
        assert bad not in JS, bad


def test_js_talks_only_to_own_origin():
    assert not re.search(r"https?://", JS)
    assert "WebSocket" not in JS and "XMLHttpRequest" not in JS
    for url in re.findall(r"getJSON\(([^)]*)\)", JS):
        assert url.strip().startswith('"/api/') or url.strip() == "url"


def test_html_has_no_inline_code_or_external_resources():
    assert not re.search(r"<script(?![^>]*\bsrc=\"/static/app\.js\")", HTML)
    assert "<style" not in HTML
    assert not re.search(r"\son[a-z]+=", HTML)
    assert not re.search(r"https?://", HTML)
    assert ' style="' not in HTML


def test_css_uses_system_fonts_only():
    assert "@import" not in CSS and "url(" not in CSS and "@font-face" not in CSS
    assert not re.search(r"https?://", CSS)
