from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Comptes : `User` (e-mail = identifiant) ; `ClientProfile` et `Invitation` arrivent en S1."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Comptes"
