"""Variables de template disponibles partout (marque, version, devise par défaut)."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest

from apps.core.currencies import DEFAULT_CURRENCY


def branding(request: HttpRequest) -> dict[str, str]:
    return {
        "BRAND_NAME": settings.BRAND_NAME,
        "APP_VERSION": settings.APP_VERSION,
        "DEFAULT_CURRENCY": DEFAULT_CURRENCY,
    }
