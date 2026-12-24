"""Jobs admin mis en file par django-rq (PRD §5.1.3, §6.6).

Une vue n'appelle **jamais** l'API : elle crée un `Job` et l'empile (`enqueue_sync`). Le
worker (`manage.py rqworker default long`) exécute `run_sync`, un emballage mince autour
de `apps.portfolios.sync.sync_portfolio` — la même fonction que la synchronisation
planifiée — et reporte l'issue dans le `Job` (`ok` / `error`) en plus du `SyncRun`.

La synchronisation **planifiée** (sans admin, donc sans `Job`) est dans `scheduler.py` :
même `sync_portfolio`, autre déclencheur, autre trace (`SyncRun` seul).

Le token de l'API ne vit que dans l'environnement du worker : rien ici ne le lit avant
`run_sync`. Une file injoignable (Redis arrêté) ne fait pas une 500 : le `Job` est créé
en `error` avec le message, l'admin voit pourquoi et peut recommencer.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone
from django_rq import get_queue

from apps.portfolios import api_client, sync
from apps.portfolios.models import Job, Portfolio, SyncRun

logger = logging.getLogger(__name__)

#: File des lectures (sync, verify) ; `long` est réservée à tick / deploy (appels LLM).
SYNC_QUEUE = "default"
#: Délai laissé au worker pour deux GET sur le ledger — très large (PRD §6.6).
SYNC_TIMEOUT = 120
#: Au-delà, un job encore `queued` trahit un worker qui ne tourne pas.
WORKER_GRACE = 60
#: états d'un job qui n'a pas encore rendu son verdict.
ACTIVE = (Job.Status.QUEUED, Job.Status.RUNNING)


def active_sync(portfolio: Portfolio) -> Job | None:
    """Le job de synchronisation encore en file ou en cours pour ce portefeuille."""
    return portfolio.jobs.filter(kind=Job.Kind.SYNC, status__in=ACTIVE).first()


def looks_stuck(job: Job) -> bool:
    """Vrai si le job attend en file depuis plus longtemps qu'un worker n'en mettrait."""
    if job.status != Job.Status.QUEUED:
        return False
    return job.created_at <= timezone.now() - timedelta(seconds=WORKER_GRACE)


def enqueue_sync(portfolio: Portfolio, *, requested_by=None) -> Job:
    """Crée le `Job` et le confie à la file ; ne lève pas : l'échec est écrit dans le job."""
    job = Job.objects.create(kind=Job.Kind.SYNC, portfolio=portfolio, requested_by=requested_by)
    try:
        rq_job = get_queue(SYNC_QUEUE).enqueue(run_sync, job.pk, job_timeout=SYNC_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - Redis muet : job en erreur, jamais une 500
        logger.exception("job #%s : mise en file impossible", job.pk)
        return _close(job, Job.Status.ERROR, message=f"file de jobs injoignable : {exc}")
    logger.info("job #%s : sync de %s mise en file %s", job.pk, portfolio.name, SYNC_QUEUE)
    job.rq_job_id = rq_job.id
    job.save(update_fields=["rq_job_id"])
    return job


def run_sync(job_id: int) -> dict:
    """Point d'entrée du worker : synchronise le portefeuille du job et clôt le `Job`."""
    job = Job.objects.select_related("portfolio").filter(pk=job_id).first()
    if job is None:
        logger.warning("job #%s : supprimé avant exécution", job_id)
        return {}
    if job.portfolio is None:
        return _close(job, Job.Status.ERROR, message="portefeuille supprimé : rien à synchroniser").result
    job.status = Job.Status.RUNNING
    job.started_at = timezone.now()
    job.save(update_fields=["status", "started_at"])
    try:
        with api_client.HedgeFundClient() as api:
            run = sync.sync_portfolio(job.portfolio, api=api, verify_chain=True)
    except api_client.ApiError as exc:  # client impossible à construire : token absent
        return _close(job, Job.Status.ERROR, message=str(exc)).result
    except Exception as exc:  # noqa: BLE001 - un job qui plante se raconte, il ne se tait pas
        logger.exception("job #%s : échec inattendu", job.pk)
        return _close(job, Job.Status.ERROR, message=f"échec inattendu : {exc}").result
    return _report(job, run).result


def _report(job: Job, run: SyncRun) -> Job:
    """Le `Job` reflète le `SyncRun` : `ok` (même partiel), ou `error` si la sync a échoué."""
    result = {"sync_run": run.pk, "sync_status": run.status, "points_added": run.points_added}
    if run.status == SyncRun.Status.ERROR:
        return _close(job, Job.Status.ERROR, message=run.error, result=result)
    detail = run.error or f"{run.points_added} point(s) ajouté(s)"  # partiel : la réserve se lit
    return _close(job, Job.Status.OK, message=detail, result=result)


def _close(job: Job, status: str, *, message: str = "", result: dict | None = None) -> Job:
    """Clôt le `Job` : verdict, message, résultat éventuel, horodatage de fin."""
    job.status = status
    job.message = message
    if result is not None:
        job.result = result
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "message", "result", "finished_at"])
    return job
