from django.apps import AppConfig


class PortfoliosConfig(AppConfig):
    """Portefeuilles, points de ledger, sync et jobs (PRD §6.4–6.7).

    En place en S1 : les modèles (`Portfolio`, `LedgerPoint` — UNIQUE portefeuille +
    session —, `SyncRun`, `Job`), le client de l'API (`api_client.py`), la
    synchronisation (`sync.py` + `manage.py sync_portfolios`), les calculs du tableau de
    bord (`metrics.py`, purs), leur rendu SVG (`svg.py` + `templatetags/charts.py`) et
    les vues client en lecture seule (`views.py` : `/dashboard/` et ses fragments HTMX).
    `jobs.py` porte le premier job admin en file RQ (`run_sync`, dit « Synchroniser
    maintenant ») et `scheduler.py` la sync planifiée (`sync_pending_portfolios`, déclarée
    dans `config/cron.py` pour `manage.py rqcron`). À suivre : les jobs
    tick/halt/resume/deploy, la vérification quotidienne de la chaîne et le cache des
    séries.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.portfolios"
    verbose_name = "Portefeuilles"
