"""Racine des routes.

/                 redirection vers /dashboard/ (`apps.core`)
/dashboard/…      tableau de bord client + fragments HTMX (`apps.portfolios`)
/login/ /logout/  authentification (`apps.accounts`)
/healthz          sonde de santé (UptimeRobot, Docker healthcheck)
/admin/…          back-office sur mesure (`apps.admin_ui`)
/tournoi/…        espace tournoi (`apps.tournament`)
/django-admin/    Django admin brut, en secours seulement (PRD Q5)
"""

from __future__ import annotations

from django.conf import settings
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", include("apps.core.urls")),
    path("", include("apps.portfolios.urls")),
    path("", include("apps.accounts.urls")),
    path("admin/", include("apps.admin_ui.urls")),
    path("tournoi/", include("apps.tournament.urls")),
]

if settings.DEBUG and "debug_toolbar" in settings.INSTALLED_APPS:
    urlpatterns.insert(0, path("__debug__/", include("debug_toolbar.urls")))
