from django.apps import AppConfig


class AdminUiConfig(AppConfig):
    """Back-office sur mesure (clients, portefeuilles, mandats, actions, audit) — vues en S1."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.admin_ui"
    verbose_name = "Back-office"
