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
from apps.portfolios.models import Job, LedgerPoint, Mandate, Portfolio, SyncRun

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
    """Branche les deux routes de l'API sur le même ledger, mandates compris (la sync les relit)."""
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(
        200, json=fund_payload(len(sessions) if fund_sessions is None else fund_sessions)
    )
    respx.get(f"{BASE}/api/paper/funds/{NAME}/ledger").respond(200, json=chain(sessions, broken_at=broken_at))
    mock_mandates()


def mandate_payload(name: str = "momentum", **extra) -> dict:
    """Un mandate tel que `GET /api/paper/mandates` le liste : nom, chemin, définition, erreur."""
    return {
        "name": name,
        "path": f"/mandates/{name}.yaml",
        "spec": {"name": name, "capital": 100000.0, "strategies": [{"name": "momentum", "weight": 1.0}]},
        "error": None,
        **extra,
    }


def mock_mandates(*entries: dict) -> None:
    """`GET /api/paper/mandates` : les mandates enregistrés (un `momentum` par défaut)."""
    respx.get(f"{BASE}/api/paper/mandates").respond(
        200, json={"root": "/mandates", "mandates": list(entries) or [mandate_payload()]}
    )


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
    mock_mandates()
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


def test_a_non_sync_job_renders_the_actions_card(admin_client, portfolio):
    """Tick, halte, reprise, vérification : la carte « Actions » suit le job, pas « Synchro »."""
    job = Job.objects.create(kind=Job.Kind.TICK, portfolio=portfolio)

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert f"Job #{job.pk}" in body and "Tick (LLM)" in body and 'id="synchro"' not in body
    assert 'id="actions"' in body
    assert f'hx-get="{reverse("admin_job_progress", args=[job.pk])}"' in body


def test_a_deploy_job_renders_its_own_card_without_a_portfolio(admin_client):
    """`deploy` n'a pas encore de portefeuille : sa carte à lui, ni « Actions » ni « Synchro »."""
    job = Job.objects.create(kind=Job.Kind.DEPLOY, payload={"name": "nouveau-fonds", "mandate": "momentum"})

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert f"Job #{job.pk}" in body and 'id="deploy"' in body
    assert 'id="actions"' not in body and 'id="synchro"' not in body


def test_a_job_without_a_portfolio_falls_back_to_the_plain_job_fragment(admin_client):
    """Hors déploiement, un job sans portefeuille (portefeuille supprimé) n'a plus de carte : le job seul."""
    job = Job.objects.create(kind=Job.Kind.TICK)

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert f"Job #{job.pk}" in body and 'id="actions"' not in body and 'id="deploy"' not in body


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


# --- Tick, halte, reprise, vérification : le bouton, la file, l'audit ------


@pytest.fixture
def write_settings(api_settings):
    """API en mode `--write` : tick, halte et reprise passent le garde-fou."""
    api_settings.HEDGE_FUND_API_WRITE = True
    return api_settings


@pytest.fixture
def queues(monkeypatch):
    """File de test qui retient aussi le nom de la file visée (`long` pour un tick)."""
    fake = FakeQueue()
    fake.queues = []

    def get_queue(name: str):
        fake.queues.append(name)
        return fake

    monkeypatch.setattr(jobs, "get_queue", get_queue)
    return fake


def test_the_tick_button_enqueues_on_the_long_queue(
    admin_client, admin_user, portfolio, queues, write_settings
):
    """Un tick part sur `long` (le LLM peut prendre des minutes) ; la vue n'appelle pas l'API."""
    response = admin_client.post(reverse("admin_portfolio_tick", args=[portfolio.name]))

    assert response.status_code == 302
    assert response["Location"] == reverse("admin_portfolio_detail", args=[NAME])
    job = Job.objects.get()
    assert (job.kind, job.status, job.payload, job.requested_by) == (
        Job.Kind.TICK,
        Job.Status.QUEUED,
        {},
        admin_user,
    )
    (call,) = queues.calls
    assert call[0] is jobs.run_tick and call[1] == (job.pk,)
    assert call[2] == {"job_timeout": write_settings.HEDGE_FUND_API_JOB_TIMEOUT}
    assert queues.queues == [jobs.LONG_QUEUE] == ["long"]
    entry = AuditLog.objects.get(action="job.tick.requested")
    assert (entry.actor, entry.target_type, entry.target_id) == (admin_user, "job", str(job.pk))
    assert entry.detail == {"portfolio": NAME, "status": "queued"}


def test_the_halt_button_carries_the_reason_in_the_job_and_the_audit(
    admin_client, admin_user, portfolio, queue, write_settings
):
    """La raison voyage dans `payload` (le worker la rejoue) et dans l'audit (l'humain la relit)."""
    response = admin_client.post(
        reverse("admin_portfolio_halt", args=[portfolio.name]),
        {"reason": "  drawdown\n  -8 % sur la semaine  "},
    )

    assert response.status_code == 302
    job = Job.objects.get()
    assert (job.kind, job.payload, job.requested_by) == (
        Job.Kind.HALT,
        {"reason": "drawdown -8 % sur la semaine"},
        admin_user,
    )
    (call,) = queue.calls
    assert call[0] is jobs.run_halt and call[2] == {"job_timeout": jobs.ACTION_TIMEOUT}
    entry = AuditLog.objects.get(action="job.halt.requested")
    assert entry.detail == {"portfolio": NAME, "status": "queued", "reason": "drawdown -8 % sur la semaine"}


def test_a_halt_without_a_usable_reason_enqueues_nothing(admin_client, portfolio, queue, write_settings):
    """Raison vide ou trop courte : refus poli, aucun job, aucune ligne d'audit."""
    for reason in ("", "   ", "ok"):
        response = admin_client.post(
            reverse("admin_portfolio_halt", args=[portfolio.name]), {"reason": reason}, follow=True
        )
        assert "Halte non demandée" in response.content.decode()

    assert Job.objects.count() == 0 and queue.calls == []
    assert not AuditLog.objects.filter(action="job.halt.requested").exists()


def test_the_resume_button_enqueues_a_resume(admin_client, portfolio, queue, write_settings):
    response = admin_client.post(reverse("admin_portfolio_resume", args=[portfolio.name]))

    assert response.status_code == 302
    job = Job.objects.get()
    assert (job.kind, job.status, job.payload) == (Job.Kind.RESUME, Job.Status.QUEUED, {})
    (call,) = queue.calls
    assert call[0] is jobs.run_resume and call[2] == {"job_timeout": jobs.ACTION_TIMEOUT}
    assert AuditLog.objects.get(action="job.resume.requested").detail == {
        "portfolio": NAME,
        "status": "queued",
    }


def test_the_verify_button_enqueues_a_local_verification(admin_client, portfolio, queue, settings):
    """La vérification ne parle pas à l'API : elle part même quand l'écriture est coupée."""
    settings.HEDGE_FUND_API_WRITE = False

    response = admin_client.post(reverse("admin_portfolio_verify", args=[portfolio.name]))

    assert response.status_code == 302
    job = Job.objects.get()
    assert (job.kind, job.status) == (Job.Kind.VERIFY, Job.Status.QUEUED)
    (call,) = queue.calls
    assert call[0] is jobs.run_verify and call[2] == {"job_timeout": jobs.VERIFY_TIMEOUT}
    assert AuditLog.objects.get(action="job.verify.requested").detail == {
        "portfolio": NAME,
        "status": "queued",
    }


def test_a_write_is_refused_when_the_api_is_read_only(admin_client, portfolio, queue, settings):
    """`HEDGE_FUND_API_WRITE=0` : rien n'est mis en file, l'admin lit pourquoi."""
    settings.HEDGE_FUND_API_WRITE = False

    for url_name in ("admin_portfolio_tick", "admin_portfolio_resume"):
        response = admin_client.post(reverse(url_name, args=[portfolio.name]), follow=True)
        assert "Écriture désactivée" in response.content.decode()
    response = admin_client.post(
        reverse("admin_portfolio_halt", args=[portfolio.name]), {"reason": "raison valable"}, follow=True
    )
    assert "Écriture désactivée" in response.content.decode()

    assert Job.objects.count() == 0 and queue.calls == []
    assert not AuditLog.objects.exists()


def test_one_write_at_a_time_per_portfolio(admin_client, portfolio, queue, write_settings):
    """Un tick pendant qu'une halte attend : refusé, pour que l'ordre des écritures reste clair."""
    admin_client.post(reverse("admin_portfolio_halt", args=[portfolio.name]), {"reason": "drawdown"})

    response = admin_client.post(reverse("admin_portfolio_tick", args=[portfolio.name]), follow=True)

    assert "déjà en file" in response.content.decode() and "halte" in response.content.decode()
    assert Job.objects.count() == 1 and len(queue.calls) == 1
    assert not AuditLog.objects.filter(action="job.tick.requested").exists()


def test_a_queued_verify_is_not_stacked(admin_client, portfolio, queue, settings):
    settings.HEDGE_FUND_API_WRITE = False
    admin_client.post(reverse("admin_portfolio_verify", args=[portfolio.name]))

    response = admin_client.post(reverse("admin_portfolio_verify", args=[portfolio.name]), follow=True)

    assert "déjà en file" in response.content.decode()
    assert Job.objects.count() == 1 and len(queue.calls) == 1


def test_the_new_actions_are_admin_posts(admin_client, client, client_user, portfolio, queue, write_settings):
    """Ni `GET`, ni un client : chaque nouvelle action est un POST réservé à l'admin."""
    urls = (
        "admin_portfolio_tick",
        "admin_portfolio_halt",
        "admin_portfolio_resume",
        "admin_portfolio_verify",
    )
    for url_name in urls:
        assert admin_client.get(reverse(url_name, args=[portfolio.name])).status_code == 405

    client.force_login(client_user)
    for url_name in urls:
        assert client.post(reverse(url_name, args=[portfolio.name])).status_code == 403
    assert Job.objects.count() == 0 and queue.calls == []


def test_the_actions_are_404_on_an_unknown_portfolio(admin_client, write_settings):
    assert admin_client.post(reverse("admin_portfolio_tick", args=["inconnu"])).status_code == 404


# --- Le worker des écritures : la session, le kill-switch, la reprise -------


def mock_tick(session: str = "2026-01-12", **fund) -> None:
    """`POST …/tick` : la séance écrite et le fonds qui la porte."""
    respx.post(f"{BASE}/api/paper/funds/{NAME}/tick").respond(
        200,
        json={
            "fund": {**fund_payload(3), "last_session": session, "nav": 102500.0, **fund},
            "record": {"session": session, "nav": 102500.0, "hash": "a" * 64},
        },
    )


def mock_halt(reason: str = "drawdown -8 %") -> None:
    """`POST …/halt` : le fonds halté, la raison relue dans `halted`."""
    respx.post(f"{BASE}/api/paper/funds/{NAME}/halt").respond(200, json={**fund_payload(2), "halted": reason})


def mock_resume() -> None:
    """`POST …/resume` : le fonds reparti, `halted` remis à `None`."""
    respx.post(f"{BASE}/api/paper/funds/{NAME}/resume").respond(200, json={**fund_payload(2), "halted": None})


@respx.mock
def test_the_tick_worker_runs_the_session_then_syncs_it(portfolio, queue, write_settings):
    """Le tick écrit la séance côté API, puis la même sync que d'habitude la fait entrer en base."""
    mock_tick("2026-01-12")
    mock_market(["2026-01-05", "2026-01-12"])
    job = jobs.enqueue_tick(portfolio)

    result = jobs.run_tick(job.pk)

    job.refresh_from_db()
    run = SyncRun.objects.get(portfolio=portfolio)
    assert job.status == Job.Status.OK and job.is_finished
    assert job.message == "Session 2026-01-12 enregistrée · 2 point(s) ajouté(s)"
    assert job.result == {
        "session": "2026-01-12",
        "nav": 102500.0,
        "sync_run": run.pk,
        "sync_status": "ok",
        "points_added": 2,
    }
    assert result == job.result  # la valeur rendue au worker est celle gardée en base
    assert portfolio.points.count() == 2
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is not None


@respx.mock
def test_the_tick_worker_reads_a_conflict_as_nothing_due(portfolio, queue, write_settings):
    """`409` : le fonds est à jour — job `ok`, message neutre, le refus de l'API en `result`."""
    respx.post(f"{BASE}/api/paper/funds/{NAME}/tick").respond(409, json={"detail": "aucune session due"})
    job = jobs.enqueue_tick(portfolio)

    jobs.run_tick(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK
    assert job.message == "Aucune session due : rien à faire."
    assert "aucune session due" in job.result["conflict"]
    assert SyncRun.objects.count() == 0 and portfolio.points.count() == 0


@respx.mock
def test_the_tick_worker_tells_both_halves_when_the_sync_fails(portfolio, queue, write_settings):
    """La séance est écrite mais le ledger ne suit pas : le job le dit en entier, en `error`."""
    mock_tick("2026-01-12")
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(503)
    job = jobs.enqueue_tick(portfolio)

    jobs.run_tick(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR
    assert "Session 2026-01-12 enregistrée" in job.message and "synchro impossible" in job.message
    assert job.result["sync_status"] == SyncRun.Status.ERROR and job.result["session"] == "2026-01-12"


@respx.mock
def test_the_halt_worker_sets_the_kill_switch_and_mirrors_it(portfolio, queue, write_settings):
    mock_halt("drawdown -8 %")
    job = jobs.enqueue_halt(portfolio, reason="drawdown -8 %")

    jobs.run_halt(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK
    assert job.message == "Fonds halté : drawdown -8 %"
    assert job.result == {"halted": "drawdown -8 %", "reason": "drawdown -8 %"}
    portfolio.refresh_from_db()
    assert portfolio.api_halted == "drawdown -8 %"  # le badge `HALTED` se lit en base, sans API


@respx.mock
def test_the_resume_worker_clears_the_kill_switch(portfolio, queue, write_settings):
    Portfolio.objects.filter(pk=portfolio.pk).update(api_halted="drawdown -8 %")
    mock_resume()
    job = jobs.enqueue_resume(portfolio)

    jobs.run_resume(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK and "Kill-switch levé" in job.message
    assert job.result == {"halted": None}
    portfolio.refresh_from_db()
    assert portfolio.api_halted == ""


@respx.mock
def test_the_resume_worker_reads_a_conflict_as_already_running(portfolio, queue, write_settings):
    respx.post(f"{BASE}/api/paper/funds/{NAME}/resume").respond(409, json={"detail": "fonds déjà en marche"})
    job = jobs.enqueue_resume(portfolio)

    jobs.run_resume(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK and job.message == "Fonds déjà en marche : rien à reprendre."
    assert "déjà en marche" in job.result["conflict"]


@respx.mock
def test_a_write_worker_refuses_when_the_api_is_read_only(portfolio, queue, api_settings):
    """Le garde-fou est aussi dans le worker : un job déjà en file ne part pas si l'écriture est coupée."""
    api_settings.HEDGE_FUND_API_WRITE = False
    job = jobs.enqueue_halt(portfolio, reason="drawdown -8 %")

    jobs.run_halt(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR and job.message == jobs.WRITE_DISABLED
    portfolio.refresh_from_db()
    assert portfolio.api_halted == ""


# --- La vérification du ledger : locale, sans token ------------------------


@respx.mock
def test_the_verify_worker_confirms_an_intact_chain_without_any_token(portfolio, queue, api_settings):
    """Le ledger déjà en base suffit : la vérification passe même sans token API."""
    mock_market(["2026-01-05", "2026-01-12"])
    sync_job = jobs.enqueue_sync(portfolio)
    jobs.run_sync(sync_job.pk)
    api_settings.HEDGE_FUND_API_TOKEN = ""
    job = jobs.enqueue_verify(portfolio)

    result = jobs.run_verify(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK and job.is_finished
    assert job.message == "Chaîne vérifiée : 2 point(s), aucune rupture."
    assert job.result == {"points": 2, "chain_ok": True, "break": None}
    assert result == job.result


@respx.mock
def test_the_verify_worker_flags_a_broken_chain(portfolio, queue, api_settings):
    """Une chaîne rompue n'est pas une panne : c'est le verdict rouge de la fiche, session à l'appui."""
    mock_market(["2026-01-05", "2026-01-12"], broken_at="2026-01-12")
    sync_job = jobs.enqueue_sync(portfolio)
    jobs.run_sync(sync_job.pk)
    job = jobs.enqueue_verify(portfolio)

    jobs.run_verify(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR and job.is_finished
    assert "rompue" in job.message and "2026-01-12" in job.message
    assert job.result == {"points": 2, "chain_ok": False, "break": job.message}


def test_the_verify_worker_on_an_empty_ledger(portfolio, queue, settings):
    settings.HEDGE_FUND_API_WRITE = False
    job = jobs.enqueue_verify(portfolio)

    jobs.run_verify(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK
    assert job.message == "Aucun point en base : rien à vérifier."
    assert job.result == {"points": 0, "chain_ok": True, "break": None}


# --- La carte « Actions » de la fiche --------------------------------------


def test_the_actions_card_polls_while_a_write_is_queued(admin_client, portfolio, queue, write_settings):
    """Tick en file : la carte se re-rend toutes les 2 s et les boutons attendent le verdict."""
    admin_client.post(reverse("admin_portfolio_tick", args=[portfolio.name]))
    job = Job.objects.get()

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert 'id="actions"' in body
    assert f'hx-get="{reverse("admin_job_progress", args=[job.pk])}"' in body
    assert 'hx-trigger="every 2s"' in body and 'hx-swap="outerHTML"' in body
    assert f"Job #{job.pk}" in body and "Tick (LLM)" in body
    assert "disabled" in body  # les écritures attendent


def test_the_actions_card_stops_polling_once_the_write_is_over(
    admin_client, portfolio, queue, write_settings
):
    admin_client.post(reverse("admin_portfolio_halt", args=[portfolio.name]), {"reason": "drawdown -8 %"})
    job = Job.objects.get()
    jobs._close(job, Job.Status.OK, message="Fonds halté : drawdown -8 %", result={"halted": "drawdown -8 %"})

    body = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()

    assert "every 2s" not in body and "hx-get" not in body
    assert "Fonds halté : drawdown -8 %" in body and "Terminé" in body
    assert "disabled" not in body  # les écritures redeviennent possibles


def test_the_portfolio_detail_shows_the_halted_badge_and_the_ledger_verdict(
    admin_client, portfolio, settings
):
    settings.HEDGE_FUND_API_WRITE = False
    Portfolio.objects.filter(pk=portfolio.pk).update(api_halted="drawdown -8 %")
    verify = Job.objects.create(kind=Job.Kind.VERIFY, portfolio=portfolio)
    jobs._close(
        verify,
        Job.Status.OK,
        message="Chaîne vérifiée : 2 point(s), aucune rupture.",
        result={"points": 2, "chain_ok": True, "break": None},
    )

    body = admin_client.get(reverse("admin_portfolio_detail", args=[portfolio.name])).content.decode()

    assert "HALTED" in body and "drawdown -8 %" in body
    assert "chaîne vérifiée" in body
    for url_name in ("admin_portfolio_tick", "admin_portfolio_halt", "admin_portfolio_resume"):
        assert f'action="{reverse(url_name, args=[portfolio.name])}"' in body
    assert f'action="{reverse("admin_portfolio_verify", args=[portfolio.name])}"' in body
    assert 'id="halt-dialog"' in body and 'data-dialog-open="halt-dialog"' in body


def test_the_actions_card_shows_a_broken_chain_as_a_red_badge(admin_client, portfolio, settings):
    settings.HEDGE_FUND_API_WRITE = False
    verify = Job.objects.create(kind=Job.Kind.VERIFY, portfolio=portfolio)
    jobs._close(
        verify,
        Job.Status.ERROR,
        message="chaîne d'empreintes rompue à la session 2026-01-12",
        result={"points": 2, "chain_ok": False, "break": "rompue"},
    )

    body = admin_client.get(reverse("admin_portfolio_detail", args=[portfolio.name])).content.decode()

    assert "rupture détectée" in body and "chaîne vérifiée" not in body


def test_the_actions_card_says_when_writes_are_disabled(admin_client, portfolio, settings):
    settings.HEDGE_FUND_API_WRITE = False

    body = admin_client.get(reverse("admin_portfolio_detail", args=[portfolio.name])).content.decode()

    assert "Écriture désactivée" in body and "HEDGE_FUND_API_WRITE=0" in body
    assert f'action="{reverse("admin_portfolio_verify", args=[portfolio.name])}"' in body


# --- Déployer un fonds (PRD §5.1.3, F5) -------------------------------------

NEW_NAME = "nouveau-fonds"


@pytest.fixture
def mandates(db):
    """Ce qu'une synchro laisse en base : un mandate déployable, un illisible avec sa raison."""
    Mandate.objects.create(name="momentum", path="/mandates/momentum.yaml", spec=mandate_payload()["spec"])
    Mandate.objects.create(name="casse", spec=None, error="strategies: field required")
    return Mandate.objects.all()


def deploy_payload(**extra) -> dict:
    """`POST /api/paper/funds` : le fonds créé (`FundDetail`), tel que l'API le rend."""
    row = {
        **fund_payload(0),
        "name": NEW_NAME,
        "mandate": "momentum",
        "universe": ["AI.PA"],
        "running": False,
        "halted": None,
        "deployed": {},
    }
    row.update(extra)
    return row


def mock_deploy(**extra) -> None:
    """`POST /api/paper/funds` → 201 : le fonds est né côté API."""
    respx.post(f"{BASE}/api/paper/funds").respond(201, json=deploy_payload(**extra))


def test_the_deploy_page_lists_the_valid_mandates_with_their_preview(admin_client, mandates, settings):
    """Le formulaire lit la base : le mandate déployable avec son aperçu, l'illisible dit pourquoi."""
    settings.HEDGE_FUND_API_WRITE = True

    response = admin_client.get(reverse("admin_portfolio_deploy"))

    body = response.content.decode()
    assert response.status_code == 200
    assert 'value="momentum"' in body and "Mandates disponibles" in body
    assert "capital" in body and "100000.0" in body  # l'aperçu JSON du mandate (guillemets échappés)
    assert 'value="casse"' not in body  # pas une option du select
    assert "strategies: field required" in body  # mais l'admin lit pourquoi


def test_the_deploy_page_says_when_no_mandate_was_synced_yet(admin_client, settings):
    """Rien en base : le formulaire le dit et n'invite pas à cliquer dans le vide."""
    settings.HEDGE_FUND_API_WRITE = True

    body = admin_client.get(reverse("admin_portfolio_deploy")).content.decode()

    assert "Aucun mandate déployable en base" in body
    assert 'name="name"' not in body  # pas de formulaire sans mandate


def test_the_deploy_form_enqueues_a_job_on_the_long_queue(
    admin_client, admin_user, mandates, queues, write_settings, monkeypatch
):
    """Le POST empile `deploy` sur `long`, journalise, et la vue n'a pas touché à l'API."""
    monkeypatch.setattr(
        jobs.api_client, "HedgeFundClient", lambda *a, **k: pytest.fail("la vue a appelé l'API")
    )

    response = admin_client.post(
        reverse("admin_portfolio_deploy"),
        {"name": NEW_NAME, "mandate": "momentum", "universe": " ai.pa , mc.pa ai.pa "},
    )

    job = Job.objects.get()
    assert response.status_code == 302
    assert response["Location"] == reverse("admin_portfolio_deploy_status", args=[job.pk])
    assert (job.kind, job.status, job.portfolio, job.requested_by) == (
        Job.Kind.DEPLOY,
        Job.Status.QUEUED,
        None,
        admin_user,
    )
    assert job.payload == {"name": NEW_NAME, "mandate": "momentum", "universe": ["AI.PA", "MC.PA"]}
    (call,) = queues.calls
    assert call[0] is jobs.run_deploy and call[1] == (job.pk,)
    assert call[2] == {"job_timeout": write_settings.HEDGE_FUND_API_JOB_TIMEOUT}
    assert queues.queues == [jobs.LONG_QUEUE] == ["long"]
    entry = AuditLog.objects.get(action="job.deploy.requested")
    assert (entry.actor, entry.target_type, entry.target_id) == (admin_user, "job", str(job.pk))
    assert entry.detail == {
        "name": NEW_NAME,
        "mandate": "momentum",
        "universe": ["AI.PA", "MC.PA"],
        "status": "queued",
    }


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"name": "Momentum CAC 40", "mandate": "momentum", "universe": "AI.PA"}, "Nom refusé"),
        ({"name": "momentum.cac40", "mandate": "momentum", "universe": "AI.PA"}, "Nom refusé"),
        ({"name": "-momentum", "mandate": "momentum", "universe": "AI.PA"}, "Nom refusé"),
        ({"name": NAME, "mandate": "momentum", "universe": "AI.PA"}, "déjà mappé"),
        ({"name": NEW_NAME, "mandate": "inconnu", "universe": "AI.PA"}, "pas déployable"),
        ({"name": NEW_NAME, "mandate": "casse", "universe": "AI.PA"}, "pas déployable"),
        ({"name": NEW_NAME, "mandate": "momentum", "universe": "  ,  "}, "Au moins un ticker"),
        ({"name": NEW_NAME, "mandate": "momentum", "universe": "AI/PA"}, "Ticker refusé"),
    ],
)
def test_a_bad_deploy_request_enqueues_nothing(
    admin_client, portfolio, mandates, queue, write_settings, payload, message
):
    """Nom, mandate ou univers refusé : le formulaire le dit, aucun job, aucune ligne d'audit."""
    response = admin_client.post(reverse("admin_portfolio_deploy"), payload)

    assert response.status_code == 200 and message in response.content.decode()
    assert Job.objects.count() == 0 and queue.calls == [] and not AuditLog.objects.exists()


def test_a_deploy_is_refused_when_the_api_is_read_only(admin_client, mandates, queue, settings):
    """`HEDGE_FUND_API_WRITE=0` : rien n'est mis en file, l'admin lit pourquoi."""
    settings.HEDGE_FUND_API_WRITE = False

    response = admin_client.post(
        reverse("admin_portfolio_deploy"),
        {"name": NEW_NAME, "mandate": "momentum", "universe": "AI.PA"},
        follow=True,
    )

    assert "Écriture désactivée" in response.content.decode()
    assert Job.objects.count() == 0 and queue.calls == [] and not AuditLog.objects.exists()


def test_only_one_deploy_at_a_time(admin_client, mandates, queues, write_settings):
    """Un second déploiement pendant qu'un job attend : renvoyé vers le suivi du premier."""
    admin_client.post(
        reverse("admin_portfolio_deploy"), {"name": "premier", "mandate": "momentum", "universe": "AI.PA"}
    )
    first = Job.objects.get()

    response = admin_client.post(
        reverse("admin_portfolio_deploy"),
        {"name": "second", "mandate": "momentum", "universe": "MC.PA"},
        follow=True,
    )

    assert response.redirect_chain[-1][0] == reverse("admin_portfolio_deploy_status", args=[first.pk])
    assert "déjà en file" in response.content.decode()
    assert Job.objects.count() == 1 and len(queues.calls) == 1 and AuditLog.objects.count() == 1


def test_the_deploy_page_is_admin_only(client, admin_client, client_user, mandates, settings):
    """Ni un client (403), ni un visiteur anonyme (login) : le formulaire de déploiement est admin."""
    settings.HEDGE_FUND_API_WRITE = True
    assert admin_client.get(reverse("admin_portfolio_deploy")).status_code == 200

    client.force_login(client_user)
    assert client.get(reverse("admin_portfolio_deploy")).status_code == 403
    assert client.get(reverse("admin_portfolio_deploy_status", args=[1])).status_code == 403

    client.logout()
    response = client.get(reverse("admin_portfolio_deploy"))
    assert response.status_code == 302 and "/login/" in response["Location"]


def test_the_portfolio_list_offers_to_deploy_a_fund(admin_client, portfolio):
    body = admin_client.get(reverse("admin_portfolio_list")).content.decode()

    assert f'href="{reverse("admin_portfolio_deploy")}"' in body and "Déployer un fonds" in body


def test_the_deploy_status_page_follows_the_job(admin_client, queue, write_settings):
    """La page de suivi : la carte du job, son polling, le nom et l'univers demandés."""
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA", "MC.PA"])

    response = admin_client.get(reverse("admin_portfolio_deploy_status", args=[job.pk]))

    body = response.content.decode()
    assert response.status_code == 200
    assert f"Job #{job.pk}" in body and "Déploiement de" in body and "AI.PA, MC.PA" in body
    assert f'hx-get="{reverse("admin_job_progress", args=[job.pk])}"' in body


def test_the_deploy_status_page_only_knows_deploy_jobs(admin_client, portfolio):
    job = Job.objects.create(kind=Job.Kind.TICK, portfolio=portfolio)

    assert admin_client.get(reverse("admin_portfolio_deploy_status", args=[job.pk])).status_code == 404


def test_the_deploy_fragment_polls_then_links_the_new_portfolio(admin_client, queue, write_settings):
    """Tant que le job vit, la carte se re-rend ; au verdict, elle s'arrête et ouvre la fiche."""
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA"])

    queued = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()
    assert 'hx-get="' in queued and 'id="deploy"' in queued and NEW_NAME in queued

    portfolio = Portfolio.objects.create(name=NEW_NAME)
    job.portfolio = portfolio
    job.save(update_fields=["portfolio"])
    jobs._close(job, Job.Status.OK, message=f"Fonds « {NEW_NAME} » déployé", result={})

    done = admin_client.get(reverse("admin_job_progress", args=[job.pk])).content.decode()
    assert "hx-get" not in done
    assert f'href="{reverse("admin_portfolio_detail", args=[NEW_NAME])}"' in done


# --- Le worker du déploiement : le fonds, le mapping, ou le refus -----------


@respx.mock
def test_the_deploy_worker_creates_the_fund_and_maps_the_portfolio(queue, write_settings):
    """Le POST réussit : le fonds est né côté API, le portefeuille naît ici, l'état est recopié."""
    mock_deploy(running=True)
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA"])

    result = jobs.run_deploy(job.pk)

    job.refresh_from_db()
    portfolio = Portfolio.objects.get(name=NEW_NAME)
    assert job.status == Job.Status.OK and job.is_finished
    assert job.portfolio == portfolio  # le suivi suit la fiche désormais
    assert job.message == f"Fonds « {NEW_NAME} » déployé (mandate momentum) : portefeuille mappé."
    assert job.result == {
        "name": NEW_NAME,
        "mandate": "momentum",
        "universe": ["AI.PA"],
        "portfolio": portfolio.pk,
        "created": True,
    }
    assert result == job.result
    assert portfolio.api_running is True and portfolio.api_halted == ""


@respx.mock
def test_the_deploy_worker_reuses_an_existing_mapping(queue, write_settings):
    """Un portefeuille de ce nom existait déjà (fond absent côté API) : le job le rattache."""
    Portfolio.objects.create(name=NEW_NAME, display_name="Déjà là")
    mock_deploy()
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA"])

    jobs.run_deploy(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.OK and job.result["created"] is False
    assert Portfolio.objects.filter(name=NEW_NAME).count() == 1
    assert job.portfolio == Portfolio.objects.get(name=NEW_NAME)


@respx.mock
def test_the_deploy_worker_reports_a_conflict_without_creating_anything(queue, write_settings):
    """409 : le fonds existe déjà côté API — un `error` qui le dit, pas de portefeuille orphelin."""
    respx.post(f"{BASE}/api/paper/funds").respond(
        409, json={"detail": f"paper fund {NEW_NAME!r} already exists"}
    )
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA"])

    jobs.run_deploy(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR and job.is_finished
    assert f"un fonds « {NEW_NAME} » existe déjà côté API" in job.message
    assert "already exists" in job.result["conflict"]
    assert not Portfolio.objects.filter(name=NEW_NAME).exists() and job.portfolio is None


@respx.mock
def test_the_deploy_worker_names_an_unknown_mandate(queue, write_settings):
    """404 : le mandate n'existe plus côté API — le job nomme le mandate, pas un code HTTP."""
    respx.post(f"{BASE}/api/paper/funds").respond(404, json={"detail": "inconnu: no saved mandate"})
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="inconnu", universe=["AI.PA"])

    jobs.run_deploy(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR
    assert job.message.startswith("mandate « inconnu » inconnu de l'API")


@respx.mock
def test_the_deploy_worker_repeats_a_validation_refusal(queue, write_settings):
    """422 : la requête a été refusée par le schéma — le pourquoi de l'API se lit tel quel."""
    respx.post(f"{BASE}/api/paper/funds").respond(422, json={"detail": "universe is empty"})
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=[])

    jobs.run_deploy(job.pk)

    job.refresh_from_db()
    assert job.status == Job.Status.ERROR
    assert job.message == "déploiement refusé par l'API : universe is empty"
    assert not Portfolio.objects.filter(name=NEW_NAME).exists()


def test_the_deploy_worker_refuses_when_writes_are_disabled(queue, api_settings):
    """Le worker revérifie `HEDGE_FUND_API_WRITE` : écriture coupée entre le clic et le job."""
    api_settings.HEDGE_FUND_API_WRITE = False
    job = jobs.enqueue_deploy(name=NEW_NAME, mandate="momentum", universe=["AI.PA"])

    jobs.run_deploy(job.pk)

    job.refresh_from_db()
    assert (job.status, job.message) == (Job.Status.ERROR, jobs.WRITE_DISABLED)
    assert not Portfolio.objects.filter(name=NEW_NAME).exists()


@respx.mock
def test_the_sync_worker_refreshes_the_mandates(portfolio, queue, api_settings):
    """« Synchroniser maintenant » relit aussi la liste des mandates : le formulaire la lit en base."""
    mock_market(["2026-01-05"])

    job = jobs.enqueue_sync(portfolio)
    jobs.run_sync(job.pk)

    assert list(Mandate.objects.values_list("name", flat=True)) == ["momentum"]
