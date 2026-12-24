from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Comptes : `User` (e-mail = identifiant), son `ClientProfile` et les `Invitation`.

    Modèles en place (S1) ; vues d'invitation, de mot de passe oublié et 2FA ensuite (S1/S2).
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Comptes"
