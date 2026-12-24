from django.apps import AppConfig


class PortfoliosConfig(AppConfig):
    """Portefeuilles, points de ledger, sync et jobs (PRD §6.4–6.7).

    Modèles en place : `Portfolio`, `LedgerPoint` (UNIQUE portefeuille + session),
    `SyncRun`, `Job`. À suivre en S1 : `api_client.py` (httpx + pydantic), `sync.py`,
    `metrics.py`, `jobs.py`.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.portfolios"
    verbose_name = "Portefeuilles"
