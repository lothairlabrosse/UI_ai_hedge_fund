from django.apps import AppConfig


class TournamentConfig(AppConfig):
    """Espace tournoi (6 écrans : sessions, détail, ticker, trades, journal, classement) — vues en S2."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.tournament"
    verbose_name = "Tournoi"
