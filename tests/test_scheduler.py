"""Sync planifiée (PRD §6.5, §9.7) : la tâche `rq.cron` et son enregistrement.

Aucun Redis en test : la configuration du planificateur (`config/cron.py`) est chargée par
`DjangoCronScheduler`, qui enregistre les jobs en mémoire (il ne touche à Redis qu'au
démarrage), et la tâche est appelée directement — c'est ce que ferait le worker. L'API est
simulée avec `respx` ; la base (`Portfolio`, `LedgerPoint`, `SyncRun`, `Job`) et l'audit
sont réels.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
import respx
from django_rq.cron import DjangoCronScheduler

from apps.core.models import AuditLog
from apps.portfolios import api_client, jobs, scheduler
from apps.portfolios.models import Job, LedgerPoint, Mandate, Portfolio, SyncRun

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
    """Branche les deux routes de l'API d'un fonds sur le même ledger, mandates compris."""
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
    mock_mandates()


def mock_mandates(*entries: dict) -> None:
    """`GET /api/paper/mandates` : la liste relue une fois par lot (vide par défaut)."""
    respx.get(f"{BASE}/api/paper/mandates").respond(
        200, json={"root": "/mandates", "mandates": list(entries)}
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

    scheduled = {job.name: job for job in plan.get_jobs()}
    cron_job = scheduled[scheduler.CRON_JOB_NAME]
    assert cron_job.func_name == "apps.portfolios.scheduler.sync_pending_portfolios"
    assert cron_job.name == "sync_portfolios"
    assert cron_job.queue_name == jobs.SYNC_QUEUE == "default"
    assert cron_job.interval == settings.SCHEDULER_SYNC_INTERVAL == 15 * 60
    assert cron_job.cron is None and cron_job.args == () and cron_job.kwargs == {}
    assert cron_job.job_options["job_timeout"] == scheduler.BATCH_TIMEOUT


def test_the_cron_config_registers_the_daily_ledger_verification():
    """Le second job planifié : la chaîne d'empreintes relue chaque jour à 06:00 (PRD §9.7)."""
    plan = DjangoCronScheduler()
    plan.load_config_from_file("config.cron")

    scheduled = {job.name: job for job in plan.get_jobs()}
    assert set(scheduled) == {scheduler.CRON_JOB_NAME, scheduler.VERIFY_CRON_JOB_NAME}
    cron_job = scheduled[scheduler.VERIFY_CRON_JOB_NAME]
    assert cron_job.func_name == "apps.portfolios.scheduler.verify_all_ledgers"
    assert cron_job.name == "verify_ledgers"
    assert cron_job.queue_name == jobs.SYNC_QUEUE == "default"
    assert cron_job.cron == "0 6 * * *" and cron_job.interval is None
    assert cron_job.args == () and cron_job.kwargs == {}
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


@respx.mock
def test_the_scheduled_sync_refreshes_the_mandates_with_nothing_pending(api_settings):
    """Rien à synchroniser : la tâche relit quand même les mandates — le déploiement les lit en base."""
    mock_mandates(
        {"name": "momentum", "path": "/mandates/momentum.yaml", "spec": {"name": "momentum"}, "error": None},
        {
            "name": "casse",
            "path": "/mandates/casse.yaml",
            "spec": None,
            "error": "strategies: field required",
        },
    )

    summary = scheduler.sync_pending_portfolios()

    assert summary == {"portfolios": 0, "points_added": 0, "partial": 0, "errors": 0}
    assert list(Mandate.objects.values_list("name", "error")) == [
        ("casse", "strategies: field required"),
        ("momentum", ""),
    ]
    assert not (SyncRun.objects.exists() or Job.objects.exists() or AuditLog.objects.exists())


@respx.mock
def test_the_scheduled_sync_carries_on_when_the_mandates_are_unreadable(alpha, api_settings):
    """Mandates en 503 : le lot synchronise quand même — la liste en base reste celle d'avant."""
    respx.get(f"{BASE}/api/paper/mandates").respond(503)  # avant `mock_fund` : la première route gagne
    mock_fund("alpha", ["2026-01-05"])

    summary = scheduler.sync_pending_portfolios()

    assert summary == {"portfolios": 1, "points_added": 1, "partial": 0, "errors": 0}
    assert alpha.points.count() == 1 and not Mandate.objects.exists()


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


# --- La vérification quotidienne de la chaîne (PRD §5.1.3, §9.7) -----------


class FakeQueue:
    """File RQ de test : elle note les mises en file (`boom` simule un Redis muet)."""

    def __init__(self, boom: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.boom = boom

    def enqueue(self, func, *args, **kwargs):
        if self.boom is not None:
            raise self.boom
        self.calls.append((func, args, kwargs))
        return SimpleNamespace(id=f"rq-{len(self.calls)}")


@pytest.fixture
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(jobs, "get_queue", lambda name: fake)
    return fake


def test_the_daily_verification_queues_one_job_per_active_portfolio(alpha, beta, queue):
    """Un `Job` par portefeuille actif : sans acteur, sans audit, la tâche n'appelle pas l'API."""
    Portfolio.objects.create(name="archived", is_active=False)

    summary = scheduler.verify_all_ledgers()

    assert summary == {"portfolios": 2, "queued": 2, "errors": 0}
    jobs_queued = Job.objects.order_by("portfolio__name")
    assert [(job.kind, job.status, job.payload, job.requested_by) for job in jobs_queued] == [
        (Job.Kind.VERIFY, Job.Status.QUEUED, {}, None),
        (Job.Kind.VERIFY, Job.Status.QUEUED, {}, None),
    ]
    assert {job.portfolio.name for job in jobs_queued} == {"alpha", "beta"}
    assert [call[0] for call in queue.calls] == [jobs.run_verify, jobs.run_verify]
    assert queue.calls[0][1] == (jobs_queued[0].pk,)
    assert queue.calls[0][2] == {"job_timeout": jobs.VERIFY_TIMEOUT}
    assert AuditLog.objects.count() == 0  # action système : personne à créditer


def test_the_daily_verification_does_not_stack_a_second_job(alpha, beta, queue):
    """Une vérification déjà en file n'est pas doublée : son verdict suffira."""
    Job.objects.create(kind=Job.Kind.VERIFY, portfolio=alpha, status=Job.Status.RUNNING)

    summary = scheduler.verify_all_ledgers()

    assert summary == {"portfolios": 2, "queued": 1, "errors": 0}
    assert Job.objects.filter(portfolio=alpha).count() == 1
    assert Job.objects.filter(portfolio=beta).count() == 1


def test_the_daily_verification_reports_a_dead_queue(alpha, beta, monkeypatch):
    """Redis muet : chaque `Job` porte la raison en `error`, la tâche ne lève pas."""
    monkeypatch.setattr(jobs, "get_queue", lambda name: FakeQueue(boom=OSError("redis down")))

    summary = scheduler.verify_all_ledgers()

    assert summary == {"portfolios": 2, "queued": 0, "errors": 2}
    assert set(Job.objects.values_list("status", flat=True)) == {Job.Status.ERROR}


def test_the_daily_verification_is_harmless_without_a_portfolio(queue):
    assert scheduler.verify_all_ledgers() == {"portfolios": 0, "queued": 0, "errors": 0}
    assert queue.calls == [] and Job.objects.count() == 0
