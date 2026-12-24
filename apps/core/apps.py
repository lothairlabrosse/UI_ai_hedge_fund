from django.apps import AppConfig


class CoreConfig(AppConfig):
    """Socle : page d'accueil (shell), `/healthz`, filtres de formatage, `AuditLog`."""

    # `AuditLog` : modèle posé en S1, vue dédiée du back-office en S2 (PRD §6.9).

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = "Socle"
