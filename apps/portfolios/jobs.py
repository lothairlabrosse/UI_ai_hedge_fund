"""Jobs admin mis en file par django-rq (PRD §5.1.3, §6.6).

Une vue n'appelle **jamais** l'API : elle crée un `Job` et l'empile (`enqueue_sync`,
`enqueue_tick`, `enqueue_halt`, `enqueue_resume`, `enqueue_deploy`, `enqueue_verify`). Le
worker (`manage.py rqworker default long`) exécute le `run_*` correspondant et reporte
l'issue dans le `Job` (`ok` / `error`) — en plus du `SyncRun` pour une synchronisation.

| action | file | délai | worker |
|--------|------|-------|--------|
| sync | `default` | 120 s | `run_sync` : `sync.sync_portfolio(verify_chain=True)` |
| tick | `long` | `HEDGE_FUND_API_JOB_TIMEOUT` (900 s) | `run_tick` : `api.tick`, puis la sync de la séance |
| halt | `default` | 60 s | `run_halt` : `api.halt_fund(name, reason)` |
| resume | `default` | 60 s | `run_resume` : `api.resume_fund(name)` |
| deploy | `long` | `HEDGE_FUND_API_JOB_TIMEOUT` (900 s) | `run_deploy` : `api.deploy_fund`, puis le mapping |
| verify | `default` | 120 s | `run_verify` : la chaîne des `LedgerPoint`, sans API |

Les quatre écritures (`tick`, `halt`, `resume`, `deploy`) ne partent que si
`HEDGE_FUND_API_WRITE` est vrai : l'API n'expose ses routes `POST` qu'en mode `--write`, et
le job le dit plutôt que d'aller chercher un 404. Après une écriture réussie, l'état du
fonds est recopié sur le portefeuille (`sync.store_fund_state`) : le badge `HALTED` de la
fiche ne vient pas d'un appel API à l'affichage.

Le `deploy` est le seul job sans portefeuille au départ : il en **crée** un (le mapping
d'un fonds qui n'existait pas encore côté API), d'où `Job.portfolio` nullable et
`enqueue_deploy(name=…, mandate=…, universe=…)` sans `Portfolio`. Un seul déploiement à la
fois (`active_deploy`) ; les quatre autres écritures restent une par portefeuille
(`active_write`).

La synchronisation **planifiée** (sans admin, donc sans `Job`) est dans `scheduler.py` :
même `sync_portfolio`, autre déclencheur, autre trace (`SyncRun` seul). En revanche la
vérification quotidienne de la chaîne passe par `enqueue_verify(..., requested_by=None)` :
un `Job` sans acteur par portefeuille actif, c'est la trace qui manque au `SyncRun`.

Le token de l'API ne vit que dans l'environnement du worker : rien ici ne le lit avant
le `run_*`. Une file injoignable (Redis arrêté) ne fait pas une 500 : le `Job` est créé
en `error` avec le message, l'admin voit pourquoi et peut recommencer.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django_rq import get_queue

from apps.portfolios import api_client, sync
from apps.portfolios.models import Job, Portfolio, SyncRun

logger = logging.getLogger(__name__)

#: File des lectures et des écritures courtes (sync, halt, resume, verify).
SYNC_QUEUE = "default"
#: File des actions qui appellent le LLM (tick, deploy) : `RQ_QUEUES["long"]` les attend.
LONG_QUEUE = "long"
#: Délai laissé au worker pour deux GET sur le ledger — très large (PRD §6.6).
SYNC_TIMEOUT = 120
#: Halte ou reprise : un POST, court. La vérification relit tout le ledger, sans réseau.
ACTION_TIMEOUT = 60
VERIFY_TIMEOUT = 120
#: Au-delà, un job encore `queued` trahit un worker qui ne tourne pas.
WORKER_GRACE = 60
#: états d'un job qui n'a pas encore rendu son verdict.
ACTIVE = (Job.Status.QUEUED, Job.Status.RUNNING)
#: Les actions qui écrivent côté API : une seule à la fois par portefeuille.
WRITE_KINDS = (Job.Kind.TICK, Job.Kind.HALT, Job.Kind.RESUME, Job.Kind.DEPLOY)
#: Message des écritures quand l'API n'est pas en mode `--write`.
WRITE_DISABLED = "écriture désactivée côté UI (HEDGE_FUND_API_WRITE=0) : rien n'a été envoyé"


def active_sync(portfolio: Portfolio) -> Job | None:
    """Le job de synchronisation encore en file ou en cours pour ce portefeuille."""
    return _active(portfolio, (Job.Kind.SYNC,))


def active_verify(portfolio: Portfolio) -> Job | None:
    """La vérification de chaîne encore en file ou en cours pour ce portefeuille."""
    return _active(portfolio, (Job.Kind.VERIFY,))


def active_write(portfolio: Portfolio) -> Job | None:
    """L'action d'écriture encore en file ou en cours : elle bloque les suivantes.

    Un tick pendant qu'une halte attend encore sa place dans la file serait joué dans le
    désordre : on n'en met qu'une à la fois, l'admin voit laquelle et attend son verdict.
    """
    return _active(portfolio, WRITE_KINDS)


def active_deploy() -> Job | None:
    """Le déploiement encore en file ou en cours — un seul à la fois, tous fonds confondus.

    Un déploiement n'a pas de portefeuille avant son verdict : il ne peut pas passer par
    `active_write`, qui se lit par portefeuille.
    """
    return Job.objects.filter(kind=Job.Kind.DEPLOY, status__in=ACTIVE).first()


def _active(portfolio: Portfolio, kinds: Sequence[str]) -> Job | None:
    """Le premier job de ces types qui n'a pas encore rendu son verdict."""
    return portfolio.jobs.filter(kind__in=kinds, status__in=ACTIVE).first()


def write_enabled() -> bool:
    """Vrai si l'API servie expose ses routes d'écriture (`HEDGE_FUND_API_WRITE`)."""
    return bool(getattr(settings, "HEDGE_FUND_API_WRITE", False))


def looks_stuck(job: Job) -> bool:
    """Vrai si le job attend en file depuis plus longtemps qu'un worker n'en mettrait."""
    if job.status != Job.Status.QUEUED:
        return False
    return job.created_at <= timezone.now() - timedelta(seconds=WORKER_GRACE)


def enqueue_sync(portfolio: Portfolio, *, requested_by=None) -> Job:
    """Crée le `Job` et le confie à la file ; ne lève pas : l'échec est écrit dans le job."""
    return _enqueue(
        Job.Kind.SYNC,
        portfolio,
        run_sync,
        queue=SYNC_QUEUE,
        timeout=SYNC_TIMEOUT,
        requested_by=requested_by,
    )


def enqueue_tick(portfolio: Portfolio, *, requested_by=None) -> Job:
    """Demande un tick : file `long`, le LLM peut prendre plusieurs minutes."""
    return _enqueue(
        Job.Kind.TICK,
        portfolio,
        run_tick,
        queue=LONG_QUEUE,
        timeout=settings.HEDGE_FUND_API_JOB_TIMEOUT,
        requested_by=requested_by,
    )


def enqueue_halt(portfolio: Portfolio, *, reason: str, requested_by=None) -> Job:
    """Demande la halte : la raison voyage dans `payload`, le worker la rejoue telle quelle."""
    return _enqueue(
        Job.Kind.HALT,
        portfolio,
        run_halt,
        queue=SYNC_QUEUE,
        timeout=ACTION_TIMEOUT,
        requested_by=requested_by,
        payload={"reason": reason},
    )


def enqueue_resume(portfolio: Portfolio, *, requested_by=None) -> Job:
    """Demande la reprise : un POST, la file `default` suffit."""
    return _enqueue(
        Job.Kind.RESUME,
        portfolio,
        run_resume,
        queue=SYNC_QUEUE,
        timeout=ACTION_TIMEOUT,
        requested_by=requested_by,
    )


def enqueue_deploy(*, name: str, mandate: str, universe: Sequence[str], requested_by=None) -> Job:
    """Demande le déploiement d'un mandate : file `long`, sans portefeuille (il va naître).

    Le nom, le mandate et l'univers voyagent dans `payload` : le worker les rejoue tels
    quels. Le portefeuille n'est mappé qu'au verdict (`_deploy`), une fois le fonds créé
    côté API — un déploiement refusé ne laisse pas de `Portfolio` orphelin.
    """
    return _enqueue(
        Job.Kind.DEPLOY,
        None,
        run_deploy,
        queue=LONG_QUEUE,
        timeout=settings.HEDGE_FUND_API_JOB_TIMEOUT,
        requested_by=requested_by,
        payload={"name": name, "mandate": mandate, "universe": list(universe)},
    )


def enqueue_verify(portfolio: Portfolio, *, requested_by=None) -> Job:
    """Demande la vérification de la chaîne : locale, sans API, courte.

    `requested_by=None` = la tâche quotidienne (`scheduler.verify_all_ledgers`), une action
    système sans acteur ; le bouton admin, lui, passe son utilisateur.
    """
    return _enqueue(
        Job.Kind.VERIFY,
        portfolio,
        run_verify,
        queue=SYNC_QUEUE,
        timeout=VERIFY_TIMEOUT,
        requested_by=requested_by,
    )


def run_sync(job_id: int) -> dict:
    """Point d'entrée du worker : synchronise le portefeuille du job et clôt le `Job`."""
    return _execute(job_id, _sync)


def run_tick(job_id: int) -> dict:
    """Point d'entrée du worker : la séance due, puis la sync de ce qu'elle a écrit."""
    return _execute(job_id, _tick)


def run_halt(job_id: int) -> dict:
    """Point d'entrée du worker : le kill-switch du fonds, avec la raison de l'admin."""
    return _execute(job_id, _halt)


def run_resume(job_id: int) -> dict:
    """Point d'entrée du worker : le kill-switch levé."""
    return _execute(job_id, _resume)


def run_verify(job_id: int) -> dict:
    """Point d'entrée du worker : la chaîne d'empreintes du ledger, relue en base."""
    return _execute(job_id, _verify, api_needed=False)


def run_deploy(job_id: int) -> dict:
    """Point d'entrée du worker : le mandate déployé côté API, puis mappé en portefeuille."""
    return _execute(job_id, _deploy)


# --- Les actions, une par job : le client API est déjà ouvert ------------------


def _sync(job: Job, api: api_client.HedgeFundClient) -> Job:
    """La sync admin : la même que la planifiée, chaîne vérifiée en plus.

    La liste des mandates est relue au passage (au mieux) : c'est elle que lit le
    formulaire de déploiement, et « Synchroniser maintenant » est le bouton qu'on clique
    quand la liste de l'API a bougé.
    """
    run = sync.sync_portfolio(job.portfolio, api=api, verify_chain=True)
    _refresh_mandates(api)
    return _report(job, run)


def _refresh_mandates(api: api_client.HedgeFundClient) -> None:
    """Relit la liste des mandates — au mieux : un échec ne change aucun verdict de job."""
    try:
        sync.refresh_mandates(api=api)
    except api_client.ApiError as exc:
        logger.warning("mandates non rafraîchis : %s", exc)


def _tick(job: Job, api: api_client.HedgeFundClient) -> Job:
    """Tick puis sync : la séance écrite côté API apparaît tout de suite dans l'UI.

    Un `409` n'est pas une panne : le fonds est à jour, la séance n'est pas due. Le job
    se clôt en `ok` avec un message neutre et garde le détail du refus dans `result`.
    """
    if not write_enabled():
        return _close(job, Job.Status.ERROR, message=WRITE_DISABLED)
    try:
        answer = api.tick(job.portfolio.name)
    except api_client.ApiConflict as exc:
        return _close(
            job,
            Job.Status.OK,
            message="Aucune session due : rien à faire.",
            result={"conflict": str(exc)},
        )
    sync.store_fund_state(job.portfolio, answer.fund)
    run = sync.sync_portfolio(job.portfolio, api=api, verify_chain=True)
    record = answer.record or {}
    session = str(record.get("session") or "")
    result = {
        "session": session,
        "nav": record.get("nav"),
        "sync_run": run.pk,
        "sync_status": run.status,
        "points_added": run.points_added,
    }
    headline = f"Session {session or '—'} enregistrée"
    if run.status == SyncRun.Status.ERROR:
        # Le tick a bien écrit la séance, le ledger n'a pas suivi : moitié de succès qui se
        # dit en entier — l'admin sait que la séance existe côté API.
        return _close(
            job,
            Job.Status.ERROR,
            message=f"{headline} ; synchro impossible : {run.error}",
            result=result,
        )
    detail = run.error or f"{run.points_added} point(s) ajouté(s)"
    return _close(job, Job.Status.OK, message=f"{headline} · {detail}", result=result)


def _halt(job: Job, api: api_client.HedgeFundClient) -> Job:
    """Le kill-switch du fonds : la raison validée par le formulaire part telle quelle."""
    if not write_enabled():
        return _close(job, Job.Status.ERROR, message=WRITE_DISABLED)
    reason = str((job.payload or {}).get("reason", "")).strip()
    try:
        fund = api.halt_fund(job.portfolio.name, reason)
    except api_client.ApiConflict as exc:  # l'API ne refuse pas une halte en double, mais soyons sourds
        return _close(
            job,
            Job.Status.OK,
            message="Fonds déjà halté : rien à faire.",
            result={"conflict": str(exc)},
        )
    sync.store_fund_state(job.portfolio, fund)
    return _close(
        job,
        Job.Status.OK,
        message=f"Fonds halté : {reason}",
        result={"halted": fund.halted, "reason": reason},
    )


def _resume(job: Job, api: api_client.HedgeFundClient) -> Job:
    """La reprise : le kill-switch levé, le fonds peut retrader."""
    if not write_enabled():
        return _close(job, Job.Status.ERROR, message=WRITE_DISABLED)
    try:
        fund = api.resume_fund(job.portfolio.name)
    except api_client.ApiConflict as exc:
        return _close(
            job,
            Job.Status.OK,
            message="Fonds déjà en marche : rien à reprendre.",
            result={"conflict": str(exc)},
        )
    sync.store_fund_state(job.portfolio, fund)
    return _close(
        job,
        Job.Status.OK,
        message="Kill-switch levé : le fonds peut retrader.",
        result={"halted": fund.halted},
    )


def _deploy(job: Job, api: api_client.HedgeFundClient) -> Job:
    """Déploie le mandate côté API, puis mappe le fonds créé en `Portfolio`.

    Le portefeuille n'existe qu'au succès : l'API refuse (404 mandate inconnu, 409 fonds
    déjà déployé, 422 nom ou univers refusé) et le job le dit, sans rien laisser en base.
    Le succès crée le mapping (ou le réutilise s'il existait déjà), recopie l'état du fonds
    (`store_fund_state`) et rattache le `Job` au portefeuille : la page de suivi propose
    alors la fiche. Les refus `409`/`422` sont des `error`, pas des `ok` neutres — un
    déploiement qui n'a rien créé n'est pas un « rien à faire ».
    """
    if not write_enabled():
        return _close(job, Job.Status.ERROR, message=WRITE_DISABLED)
    payload = job.payload or {}
    name = str(payload.get("name", "")).strip()
    mandate = str(payload.get("mandate", "")).strip()
    universe = [str(ticker) for ticker in payload.get("universe", [])]
    try:
        fund = api.deploy_fund(name, mandate, universe)
    except api_client.ApiNotFound as exc:
        return _close(
            job,
            Job.Status.ERROR,
            message=f"mandate « {mandate} » inconnu de l'API : {exc}",
            result={"name": name, "mandate": mandate},
        )
    except api_client.ApiConflict as exc:
        return _close(
            job,
            Job.Status.ERROR,
            message=f"un fonds « {name} » existe déjà côté API : {exc}",
            result={"name": name, "mandate": mandate, "conflict": str(exc)},
        )
    except api_client.ApiValidation as exc:
        return _close(
            job,
            Job.Status.ERROR,
            message=f"déploiement refusé par l'API : {exc}",
            result={"name": name, "mandate": mandate, "invalid": str(exc)},
        )
    portfolio, created = Portfolio.objects.get_or_create(name=name)
    sync.store_fund_state(portfolio, fund)
    job.portfolio = portfolio
    job.save(update_fields=["portfolio"])
    deployed_mandate = fund.mandate or mandate
    return _close(
        job,
        Job.Status.OK,
        message=f"Fonds « {name} » déployé (mandate {deployed_mandate}) : portefeuille mappé.",
        result={
            "name": name,
            "mandate": deployed_mandate,
            "universe": list(fund.universe) or universe,
            "portfolio": portfolio.pk,
            "created": created,
        },
    )


def _verify(job: Job, _api: None) -> Job:
    """Relit toute la chaîne en base, du plus ancien point au dernier.

    Une rupture n'est pas un échec de la vérification mais elle se voit comme telle : le
    job finit en `error`, avec la session fautive dans le message — c'est le badge rouge de
    la fiche. Aucun appel API : le ledger local est la copie de référence.
    """
    rows = list(job.portfolio.points.order_by("session"))
    result = {"points": len(rows), "chain_ok": True, "break": None}
    if not rows:
        return _close(job, Job.Status.OK, message="Aucun point en base : rien à vérifier.", result=result)
    problem = sync.chain_break(rows)
    if problem:
        return _close(
            job,
            Job.Status.ERROR,
            message=problem,
            result={**result, "chain_ok": False, "break": problem},
        )
    return _close(
        job,
        Job.Status.OK,
        message=f"Chaîne vérifiée : {len(rows)} point(s), aucune rupture.",
        result=result,
    )


# --- Le socle : mise en file, exécution, clôture ------------------------------


def _enqueue(
    kind: str,
    portfolio: Portfolio | None,
    func: Callable[[int], dict],
    *,
    queue: str,
    timeout: int,
    requested_by=None,
    payload: dict | None = None,
) -> Job:
    """Crée le `Job` et le confie à sa file ; ne lève pas : l'échec est écrit dans le job.

    `portfolio=None` pour un déploiement : le fonds n'existe pas encore côté API, le worker
    créera le portefeuille au verdict.
    """
    payload = payload or {}
    job = Job.objects.create(kind=kind, portfolio=portfolio, requested_by=requested_by, payload=payload)
    try:
        rq_job = get_queue(queue).enqueue(func, job.pk, job_timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - Redis muet : job en erreur, jamais une 500
        logger.exception("job #%s : mise en file impossible", job.pk)
        return _close(job, Job.Status.ERROR, message=f"file de jobs injoignable : {exc}")
    label = Job.Kind(kind).label.lower()
    target = portfolio.name if portfolio is not None else str(payload.get("name", "—"))
    logger.info("job #%s : %s de %s mise en file %s", job.pk, label, target, queue)
    job.rq_job_id = rq_job.id
    job.save(update_fields=["rq_job_id"])
    return job


def _execute(
    job_id: int,
    action: Callable[[Job, api_client.HedgeFundClient | None], Job],
    *,
    api_needed: bool = True,
) -> dict:
    """Le chemin commun des workers : charger, marquer `running`, agir, clôturer, rendre.

    Job disparu (supprimé, jamais existé) : rien à faire, `{}`. Portefeuille effacé
    entre-temps : `error` immédiate — inutile d'ouvrir un client (un `deploy` n'a pas de
    portefeuille au départ : c'est lui qui le crée, ce n'est pas une erreur).
    `api_needed=False` pour la vérification, qui ne parle qu'à la base : sans token elle
    doit passer quand même.
    """
    job = Job.objects.select_related("portfolio").filter(pk=job_id).first()
    if job is None:
        logger.warning("job #%s : supprimé avant exécution", job_id)
        return {}
    if job.portfolio is None and job.kind != Job.Kind.DEPLOY:
        return _close(job, Job.Status.ERROR, message="portefeuille supprimé : rien à faire").result
    job.status = Job.Status.RUNNING
    job.started_at = timezone.now()
    job.save(update_fields=["status", "started_at"])
    try:
        if api_needed:
            with api_client.HedgeFundClient() as api:
                job = action(job, api)
        else:
            job = action(job, None)
    except api_client.ApiError as exc:  # client impossible à construire, ou refus non traité
        return _close(job, Job.Status.ERROR, message=str(exc)).result
    except Exception as exc:  # noqa: BLE001 - un job qui plante se raconte, il ne se tait pas
        logger.exception("job #%s : échec inattendu", job.pk)
        return _close(job, Job.Status.ERROR, message=f"échec inattendu : {exc}").result
    return job.result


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
