from django.apps import AppConfig


class CoreConfig(AppConfig):
    """Socle : page d'accueil (shell), `/healthz`, filtres de formatage, `AuditLog` (S2)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = "Socle"
