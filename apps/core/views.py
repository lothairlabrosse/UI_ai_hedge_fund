"""Vues du socle : la page d'accueil (shell applicatif) et la sonde de santé."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


@login_required
@require_GET
def home(request: HttpRequest):
    """Tableau de bord. S0 : coquille vide ; les portefeuilles arrivent avec la sync (S1)."""
    return render(request, "pages/home.html")


def _database_ok() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # noqa: BLE001 - la sonde répond « ko », elle ne doit jamais lever
        return False
    return True


def _cache_ok() -> bool:
    try:
        cache.set("healthz", "ok", 10)
        return cache.get("healthz") == "ok"
    except Exception:  # noqa: BLE001
        return False


@require_GET
@never_cache
def healthz(request: HttpRequest) -> JsonResponse:
    """`200` si la base et le cache répondent, `503` sinon (UptimeRobot, healthcheck Docker)."""
    checks = {"database": _database_ok(), "cache": _cache_ok()}
    healthy = all(checks.values())
    return JsonResponse(
        {"status": "ok" if healthy else "degraded", "checks": checks, "version": settings.APP_VERSION},
        status=200 if healthy else 503,
    )
