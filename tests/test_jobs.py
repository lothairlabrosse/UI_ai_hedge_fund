"""Jobs admin (PRD §5.1.3, §6.5, §6.6) : « Synchroniser maintenant », file RQ et suivi HTMX.

Aucun Redis en test : `jobs.get_queue` est remplacé par une file qui note ce qu'on lui
confie sans rien consommer, et le worker est appelé directement (`jobs.run_sync`). L'API
est simulée avec `respx` ; la base (`Job`, `SyncRun`, `LedgerPoint`) et l'audit sont réels.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace

import pytest
import respx
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditLog
from apps.portfolios import api_client, jobs
from apps.portfolios.models import Job, LedgerPoint, Portfolio, SyncRun

pytestmark = pytest.mark.django_db

BASE = "http://api.test"
TOKEN = "jeton-de-test-001"
NAME = "momentum-cac40"


def fund_payload(sessions: int) -> dict:
    """`GET /api/paper/funds/{name}` : la fiche du fonds et ses compteurs."""
    return {"name": NAME, "mandate": "momentum", "universe": ["AI.PA"], "sessions": sessions}


def chain(sessions: list[str], *, broken_at: str | None = None) -> dict:
    """Le ledger du fonds : une chaîne d'empreintes, rompue à `broken_at` si demandé."""
    points = []
    previous = None
    for index, session in enumerate(sessions):
        digest = hashlib.sha256(f"{NAME}:{session}".encode()).hexdigest()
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
    return {"name": NAME, "count": len(points), "points": points}


def mock_market(
    sessions: list[str], *, fund_sessions: int | None = None, broken_at: str | None = None
) -> None:
    """Branche les deux routes de l'API sur le même ledger."""
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(
        200, json=fund_payload(len(sessions) if fund_sessions is None else fund_sessions)
    )
    respx.get(f"{BASE}/api/paper/funds/{NAME}/ledger").respond(200, json=chain(sessions, broken_at=broken_at))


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


@pytest.fixture
def api_settings(settings, monkeypatch):
    """Les réglages de l'API (`respx` intercepte httpx) et un `sleep` instantané."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = TOKEN
    settings.HEDGE_FUND_API_TIMEOUT = 1
    monkeypatch.setattr(api_client.time, "sleep", lambda _seconds: None)
    return settings


@pytest.fixture
def portfolio(db) -> Portfolio:
    return Portfolio.objects.create(name=NAME, display_name="Momentum CAC 40", base_currency="EUR")


@pytest.fixture
def admin_client(client, admin_user):
    client.force_login(admin_user)
    return client


# --- Le bouton : empiler, jamais appeler -----------------------------------


def test_the_button_enqueues_a_job_and_audits_it(admin_client, admin_user, portfolio, queue, monkeypatch):
    """Le POST crée le `Job`, le confie à `default` et laisse une ligne d'audit."""
    called = []
    monkeypatch.setattr(jobs.api_client, "HedgeFundClient", lambda *a, **k: called.append(1))

    response = admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))

    assert response.status_code == 302
    assert response["Location"] == reverse("admin_portfolio_detail", args=[NAME])
    assert called == []  # la vue n'a pas touché à l'API : c'est le worker qui le fera
    job = Job.objects.get()
    assert (job.kind, job.status, job.portfolio, job.requested_by) == (
        Job.Kind.SYNC,
        Job.Status.QUEUED,
        portfolio,
        admin_user,
    )
    assert job.rq_job_id == "rq-1" and job.started_at is None and job.finished_at is None
    (call,) = queue.calls
    assert call[0] is jobs.run_sync and call[1] == (job.pk,) and call[2] == {"job_timeout": jobs.SYNC_TIMEOUT}
    entry = AuditLog.objects.get(action="job.sync.requested")
    assert (entry.actor, entry.target_type, entry.target_id) == (admin_user, "job", str(job.pk))
    assert entry.detail == {"portfolio": NAME, "status": "queued"}


def test_a_queued_sync_is_not_stacked(admin_client, portfolio, queue):
    """Deux clics pendant qu'un job attend : un seul `Job`, le second est écarté poliment."""
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))

    response = admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]), follow=True)

    assert Job.objects.count() == 1 and len(queue.calls) == 1
    assert "déjà en file" in response.content.decode()


def test_a_dead_queue_is_reported_on_the_job(monkeypatch, admin_client, portfolio):
    """Redis muet : le `Job` existe en `error` avec la raison, l'admin voit le message."""
    monkeypatch.setattr(jobs, "get_queue", lambda name: FakeQueue(boom=OSError("redis down")))

    response = admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]), follow=True)

    job = Job.objects.get()
    assert job.status == Job.Status.ERROR and job.is_finished is True
    assert "injoignable" in job.message and "redis down" in job.message
    assert "Synchronisation non lancée" in response.content.decode()
    assert AuditLog.objects.get(action="job.sync.requested").detail["status"] == "error"


def test_the_sync_button_is_an_admin_post(admin_client, client, client_user, portfolio, queue):
    """Ni `GET`, ni un client : le bouton est un POST réservé à l'admin."""
    assert admin_client.get(reverse("admin_portfolio_sync", args=[portfolio.name])).status_code == 405

    client.force_login(client_user)
    assert client.post(reverse("admin_portfolio_sync", args=[portfolio.name])).status_code == 403
    assert Job.objects.count() == 0 and queue.calls == []


# --- Le worker : la même sync que le planifié, emballée dans le Job --------


@respx.mock
def test_the_worker_syncs_and_closes_the_job(portfolio, queue, api_settings):
    mock_market(["2026-01-05", "2026-01-12"])
    job = jobs.enqueue_sync(portfolio)

    result = jobs.run_sync(job.pk)

    job.refresh_from_db()
    run = SyncRun.objects.get(portfolio=portfolio)
    assert (job.status, job.is_finished) == (Job.Status.OK, True)
    assert job.started_at is not None and job.finished_at is not None
    assert job.message == "2 point(s) ajouté(s)"
    assert job.result == {"sync_run": run.pk, "sync_status": "ok", "points_added": 2}
    assert result == job.result  # la valeur rendue au worker est celle gardée en base
    assert (run.status, run.points_added) == (SyncRun.Status.OK, 2)
    assert LedgerPoint.objects.filter(portfolio=portfolio).count() == 2
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is not None


@respx.mock
def test_the_worker_keeps_a_broken_chain_as_a_warning(portfolio, queue, api_settings):
    """Chaîne rompue : la sync est `partial` — le job est `ok` mais dit la réserve."""
    mock_market(["2026-01-05", "2026-01-12"], broken_at="2026-01-12")
    job = jobs.enqueue_sync(portfolio)

    jobs.run_sync(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK and job.is_finished
    assert "rompue" in job.message and job.result["sync_status"] == SyncRun.Status.PARTIAL
    assert portfolio.points.count() == 2  # les points restent écrits, l'admin est prévenu


@respx.mock
def test_the_worker_marks_an_unreachable_api_as_an_error(portfolio, queue, api_settings):
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(503)
    job = jobs.enqueue_sync(portfolio)

    jobs.run_sync(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR and job.is_finished and job.finished_at is not None
    assert job.message  # la raison de l'API, lisible telle quelle sur la fiche
    assert job.result["sync_status"] == SyncRun.Status.ERROR
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is None and portfolio.points.count() == 0


def test_the_worker_reports_a_missing_token(portfolio, queue, settings):
    """Sans token le client ne se construit même pas : le job le dit, sans `SyncRun`."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = ""
    job = jobs.enqueue_sync(portfolio)

    jobs.run_sync(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR
    assert "HEDGE_FUND_API_TOKEN" in job.message
    assert SyncRun.objects.filter(portfolio=portfolio).count() == 0


def test_the_worker_survives_a_job_or_a_portfolio_that_is_gone(portfolio, queue):
    """Job supprimé avant exécution, ou portefeuille effacé entre-temps : pas de crash."""
    assert jobs.run_sync(999_999) == {}

    orphan = Job.objects.create(kind=Job.Kind.SYNC, portfolio=None)
    jobs.run_sync(orphan.pk)

    orphan.refresh_from_db()
    assert orphan.status == Job.Status.ERROR and "portefeuille supprimé" in orphan.message


# --- Le suivi : la carte « Synchro » se re-rend tant que le job tourne ------


def test_the_sync_card_polls_while_the_job_is_queued(admin_client, portfolio, queue):
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))
    job = Job.objects.get()

    response = admin_client.get(reverse("admin_job_progress", args=[job.pk]))
    body = response.content.decode()

    assert response.status_code == 200
    assert 'id="synchro"' in body
    assert f'hx-get="{reverse("admin_job_progress", args=[job.pk])}"' in body
    assert 'hx-trigger="every 2s"' in body and 'hx-swap="outerHTML"' in body
    assert f"Job #{job.pk}" in body and "en file" in body
    assert "disabled" in body  # le bouton attend le verdict du worker


def test_the_sync_card_stops_polling_once_the_job_is_over(admin_client, portfolio, queue):
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))
    job = Job.objects.get()
    jobs._close(job, Job.Status.OK, message="3 point(s) ajouté(s)", result={"sync_status": "ok"})

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert "every 2s" not in body and "hx-get" not in body
    assert "Job #" in body and "Terminé" in body and "3 point(s) ajouté(s)" in body
    assert "disabled" not in body  # le bouton redevient cliquable


def test_an_error_job_shows_its_reason(admin_client, portfolio, queue):
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))
    job = Job.objects.get()
    jobs._close(job, Job.Status.ERROR, message="file de jobs injoignable : redis down")

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert "Erreur" in body and "file de jobs injoignable : redis down" in body
    assert "hx-get" not in body


def test_a_job_still_queued_after_the_grace_period_flags_the_missing_worker(admin_client, portfolio, queue):
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))
    job = Job.objects.get()
    Job.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(seconds=jobs.WORKER_GRACE + 5))
    job.refresh_from_db()

    assert jobs.looks_stuck(job) is True
    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()
    assert "rqworker" in body


def test_a_running_job_is_never_called_stuck(portfolio):
    stale = timezone.now() - timedelta(seconds=jobs.WORKER_GRACE + 5)
    job = Job.objects.create(kind=Job.Kind.SYNC, portfolio=portfolio, status=Job.Status.RUNNING)
    Job.objects.filter(pk=job.pk).update(created_at=stale)
    job.refresh_from_db()

    assert jobs.looks_stuck(job) is False


def test_the_progress_fragment_is_admin_only(client, client_user, portfolio, queue):
    job = jobs.enqueue_sync(portfolio)

    client.force_login(client_user)

    assert client.get(reverse("admin_job_progress", args=[job.pk])).status_code == 403


def test_a_non_sync_job_falls_back_to_the_plain_job_fragment(admin_client, portfolio):
    """Tick, deploy, verify : pas de carte « Synchro » à re-rendre, juste l'état du job."""
    job = Job.objects.create(kind=Job.Kind.TICK, portfolio=portfolio)

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert f"Job #{job.pk}" in body and "Tick (LLM)" in body and 'id="synchro"' not in body


def test_the_portfolio_detail_shows_the_button_and_follows_the_job(admin_client, portfolio, queue):
    admin_client.post(reverse("admin_portfolio_sync", args=[portfolio.name]))
    job = Job.objects.get()

    body = admin_client.get(reverse("admin_portfolio_detail", args=[portfolio.name])).content.decode()

    assert f'action="{reverse("admin_portfolio_sync", args=[portfolio.name])}"' in body
    assert "Synchroniser maintenant" in body
    assert f'hx-get="{reverse("admin_job_progress", args=[job.pk])}"' in body
    assert f"Job #{job.pk}" in body


def test_the_portfolio_list_offers_the_same_sync_button(admin_client, portfolio, queue):
    body = admin_client.get(reverse("admin_portfolio_list")).content.decode()

    assert f'action="{reverse("admin_portfolio_sync", args=[portfolio.name])}"' in body
    assert "Synchroniser" in body
