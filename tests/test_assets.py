"""Assets du socle : présents sur disque, et le CSS compilé contient bien les tokens Midnight."""

from __future__ import annotations

from django.conf import settings
from django.contrib.staticfiles import finders
from django.urls import reverse

ASSETS = [
    "dist/app.css",
    "img/favicon.svg",
    "js/theme.js",
    "js/app.js",
    "vendor/htmx.min.js",
    "fonts/InterVariable.woff2",
    "fonts/JetBrainsMonoVariable.woff2",
]


def test_static_assets_are_present():
    missing = [asset for asset in ASSETS if finders.find(asset) is None]

    assert missing == []


def test_compiled_css_carries_the_dark_and_light_tokens():
    css = (settings.BASE_DIR / "static" / "dist" / "app.css").read_text(encoding="utf-8")

    for token in ("--bg:#0a0d14", "--accent:#22d3ee", "--up:#10b981", "--down:#f43f5e"):
        assert token in css, token
    assert '[data-theme="light"]' in css or "[data-theme=light]" in css
    assert "--accent:#0891b2" in css
    # Les composants du socle sont bien émis.
    for component in (".btn-primary", ".btn-ghost", ".input", ".nav-link", ".card", ".auth-glow"):
        assert component in css, component
    # Aucune police distante : tout est self-hosté.
    assert "fonts.googleapis.com" not in css and "cdn.jsdelivr.net" not in css


def test_login_page_only_references_local_assets(client):
    body = client.get(reverse("login")).content.decode()

    assert "http://" not in body and "https://" not in body
