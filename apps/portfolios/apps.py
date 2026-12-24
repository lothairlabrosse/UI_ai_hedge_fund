from django.apps import AppConfig


class PortfoliosConfig(AppConfig):
    """Portefeuilles, points de ledger, sync et jobs — modèles et client API en S1.

    Plan (PRD §6.4, §6.5) : `Portfolio`, `LedgerPoint` (UNIQUE portefeuille + session),
    `SyncRun`, `Job` ; `api_client.py` (httpx + pydantic), `metrics.py`, `sync.py`, `jobs.py`.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.portfolios"
    verbose_name = "Portefeuilles"
