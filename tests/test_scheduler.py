"""Sync planifiée (PRD §6.5, §9.7) : la tâche `rq.cron` et son enregistrement.

Aucun Redis en test : la configuration du planificateur (`config/cron.py`) est chargée par
`DjangoCronScheduler`, qui enregistre les jobs en mémoire (il ne touche à Redis qu'au
démarrage), et la tâche est appelée directement — c'est ce que ferait le worker. L'API est
simulée avec `respx` ; la base (`Portfolio`, `LedgerPoint`, `SyncRun`, `Job`) et l'audit
sont réels.
"""

from __future__ import annotations

import hashlib

import pytest
import respx
from django_rq.cron import DjangoCronScheduler

from apps.core.models import AuditLog
from apps.portfolios import api_client, jobs, scheduler
from apps.portfolios.models import Job, LedgerPoint, Portfolio, SyncRun

pytestmark = pytest.mark.django_db

BASE = "http://api.test"
TOKEN = "jeton-de-test-001"


def chain(name: str, sessions: list[str], *, broken_at: str | None = None) -> dict:
    """Le ledger d'un fonds : une chaîne d'empreintes, rompue à `broken_at` si demandé."""
    points = []
    previous = None
    for index, session in enumerate(sessions):
        digest = hashlib.sha256(f"{name}:{session}".encode()).hexdigest()
        points.append(
            {
                "session": session,
                "nav": 100000.0 + index * 1250.0,
                "cash": 40000.0,
                "benchmark": "CAC40",
                "benchmark_close": 7500.0 + index,
                "positions": {"AI.PA": 10},
                "marks": {"AI.PA": 150.0},
                "prev_hash": "0" * 64 if session == broken_at else previous,
                "hash": digest,
            }
        )
        previous = digest
    return {"name": name, "count": len(points), "points": points}


def mock_fund(
    name: str, sessions: list[str], *, fund_sessions: int | None = None, broken_at: str | None = None
) -> None:
    """Branche les deux routes de l'API d'un fonds sur le même ledger."""
    respx.get(f"{BASE}/api/paper/funds/{name}").respond(
        200,
        json={
            "name": name,
            "mandate": "momentum",
            "universe": ["AI.PA"],
            "sessions": len(sessions) if fund_sessions is None else fund_sessions,
        },
    )
    respx.get(f"{BASE}/api/paper/funds/{name}/ledger").respond(
        200, json=chain(name, sessions, broken_at=broken_at)
    )


@pytest.fixture
def api_settings(settings, monkeypatch):
    """Les réglages de l'API (`respx` intercepte httpx) et un `sleep` instantané."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = TOKEN
    settings.HEDGE_FUND_API_TIMEOUT = 1
    monkeypatch.setattr(api_client.time, "sleep", lambda _seconds: None)
    return settings


@pytest.fixture
def alpha(db) -> Portfolio:
    return Portfolio.objects.create(name="alpha", display_name="Alpha", base_currency="EUR")


@pytest.fixture
def beta(db) -> Portfolio:
    return Portfolio.objects.create(name="beta", display_name="Beta")


# --- L'enregistrement auprès du planificateur ------------------------------


def test_the_cron_config_registers_the_periodic_sync(settings):
    """`config.cron` déclare un job : la sync des portefeuilles sur `default`, toutes les 15 min."""
    plan = DjangoCronScheduler()
    plan.load_config_from_file("config.cron")

    (cron_job,) = plan.get_jobs()
    assert cron_job.func_name == "apps.portfolios.scheduler.sync_pending_portfolios"
    assert cron_job.name == scheduler.CRON_JOB_NAME == "sync_portfolios"
    assert cron_job.queue_name == jobs.SYNC_QUEUE == "default"
    assert cron_job.interval == settings.SCHEDULER_SYNC_INTERVAL == 15 * 60
    assert cron_job.cron is None and cron_job.args == () and cron_job.kwargs == {}
    assert cron_job.job_options["job_timeout"] == scheduler.BATCH_TIMEOUT


# --- La tâche : le lot planifié, et rien d'autre ----------------------------


@respx.mock
def test_the_scheduled_sync_takes_only_active_auto_sync_portfolios(alpha, api_settings):
    """Le lot, c'est `pending_portfolios()` : archivés et `auto_sync=False` restent à quai."""
    archived = Portfolio.objects.create(name="archived", is_active=False)
    manual = Portfolio.objects.create(name="manual", auto_sync=False)
    mock_fund("alpha", ["2026-01-05", "2026-01-12"])

    summary = scheduler.sync_pending_portfolios()

    assert summary == {"portfolios": 1, "points_added": 2, "partial": 0, "errors": 0}
    assert LedgerPoint.objects.filter(portfolio=alpha).count() == 2
    alpha.refresh_from_db()
    assert alpha.last_synced_at is not None
    for untouched in (archived, manual):
        assert not untouched.points.exists() and not untouched.sync_runs.exists()
        untouched.refresh_from_db()
        assert untouched.last_synced_at is None


@respx.mock
def test_the_scheduled_sync_leaves_no_job_nor_audit(alpha, api_settings):
    """Action système : des `SyncRun` et rien d'autre — ni `Job`, ni acteur, ni audit."""
    mock_fund("alpha", ["2026-01-05"])

    scheduler.sync_pending_portfolios()

    assert SyncRun.objects.filter(portfolio=alpha).count() == 1
    assert Job.objects.count() == 0
    assert AuditLog.objects.count() == 0


@respx.mock
def test_the_scheduled_sync_does_not_verify_the_chain(alpha, api_settings):
    """Chaîne rompue : la sync planifiée ne vérifie pas (c'est la tâche quotidienne, §9.7)."""
    mock_fund("alpha", ["2026-01-05", "2026-01-12"], broken_at="2026-01-12")

    summary = scheduler.sync_pending_portfolios()

    run = SyncRun.objects.get(portfolio=alpha)
    assert (run.status, run.points_added, run.error) == (SyncRun.Status.OK, 2, "")
    assert summary["partial"] == 0 and alpha.points.count() == 2


@respx.mock
def test_the_scheduled_sync_counts_a_partial_run(alpha, api_settings):
    """Ledger plus court que les sessions annoncées : `partial`, compté comme tel."""
    mock_fund("alpha", ["2026-01-05", "2026-01-12"], fund_sessions=3)

    summary = scheduler.sync_pending_portfolios()

    run = SyncRun.objects.get(portfolio=alpha)
    assert run.status == SyncRun.Status.PARTIAL and "3 session(s)" in run.error
    assert summary == {"portfolios": 1, "points_added": 2, "partial": 1, "errors": 0}


@respx.mock
def test_the_scheduled_sync_carries_on_after_a_failing_portfolio(alpha, beta, api_settings):
    """Un fonds en erreur n'arrête pas le lot : chacun son `SyncRun`, la tâche ne lève pas."""
    respx.get(f"{BASE}/api/paper/funds/alpha").respond(503)
    mock_fund("beta", ["2026-01-05", "2026-01-12"])

    summary = scheduler.sync_pending_portfolios()

    assert SyncRun.objects.get(portfolio=alpha).status == SyncRun.Status.ERROR
    assert beta.points.count() == 2
    assert summary == {"portfolios": 2, "points_added": 2, "partial": 0, "errors": 1}


@respx.mock
def test_the_scheduled_sync_skips_a_portfolio_held_by_an_admin_job(alpha, beta, api_settings):
    """Un portefeuille qu'un admin synchronise déjà (job actif) est laissé à ce job."""
    admin_job = Job.objects.create(kind=Job.Kind.SYNC, portfolio=alpha, status=Job.Status.RUNNING)
    mock_fund("beta", ["2026-01-05"])

    scheduler.sync_pending_portfolios()

    assert not SyncRun.objects.filter(portfolio=alpha).exists()
    assert beta.points.count() == 1
    admin_job.refresh_from_db()
    assert admin_job.status == Job.Status.RUNNING  # la tâche n'y a pas touché


def test_the_scheduled_sync_reports_a_missing_token(alpha, settings):
    """Sans token, le client ne se construit pas : la tâche le dit, sans `SyncRun`."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = ""

    summary = scheduler.sync_pending_portfolios()

    assert summary["errors"] == 1 and "HEDGE_FUND_API_TOKEN" in summary["error"]
    assert SyncRun.objects.count() == 0


def test_the_scheduled_sync_is_harmless_with_nothing_pending(settings, monkeypatch):
    """Rien à prendre : la tâche rend des zéros et ne construit même pas de client."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = TOKEN
    monkeypatch.setattr(api_client, "HedgeFundClient", lambda *a, **k: pytest.fail("client construit"))

    assert scheduler.sync_pending_portfolios() == {
        "portfolios": 0,
        "points_added": 0,
        "partial": 0,
        "errors": 0,
    }


@respx.mock
def test_the_scheduled_sync_survives_an_unexpected_crash(alpha, beta, api_settings, monkeypatch):
    """Même une exception inattendue sur un fonds ne prive pas les autres de leur sync."""
    real = scheduler.sync.sync_portfolio

    def flaky(portfolio, **kwargs):
        if portfolio.name == "alpha":
            raise RuntimeError("boom")
        return real(portfolio, **kwargs)

    monkeypatch.setattr(scheduler.sync, "sync_portfolio", flaky)
    mock_fund("beta", ["2026-01-05"])

    summary = scheduler.sync_pending_portfolios()

    assert summary == {"portfolios": 2, "points_added": 1, "partial": 0, "errors": 1}
    assert beta.points.count() == 1
