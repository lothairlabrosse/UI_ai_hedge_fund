"""Tâches planifiées (PRD §6.5, §9.7) : la sync périodique et la vérification quotidienne.

Le planificateur (celui de RQ : `manage.py rqcron config.cron`, déclaré par
`config/cron.py`) n'appelle **pas** l'API lui-même : il empile `sync_pending_portfolios`
sur la file `default` au rythme de `SCHEDULER_SYNC_INTERVAL` (15 min par défaut), et
c'est le worker (`manage.py rqworker default long`) qui la joue — lui seul détient
`HEDGE_FUND_API_TOKEN`.

Ce que la tâche de sync laisse derrière elle : des `SyncRun` (un par portefeuille actif en
`auto_sync`) et `Portfolio.last_synced_at`. Rien d'autre — pas de `Job`, pas d'acteur,
pas d'entrée d'audit : c'est une action système, le `SyncRun` en est la trace (à la
différence du bouton « Synchroniser maintenant », §5.1.3). `verify_chain=False` : la
chaîne d'empreintes se vérifie à part, quotidiennement (§9.7) ; inutile d'en payer le
coût toutes les 15 minutes. Elle relit aussi la liste des mandates, une fois par lot
(`sync.refresh_mandates`) : le formulaire de déploiement la lit en base, jamais l'API.

La vérification quotidienne (`verify_all_ledgers`, cron `0 6 * * *`) n'écrit rien non
plus : elle **empile** un `Job` `verify` par portefeuille actif (`requested_by=None`,
action système). Le verdict du job — `ok` ou `error` avec la session fautive — est ce que
la fiche lit pour son badge « chaîne vérifiée » / « rupture détectée ».
"""

from __future__ import annotations

import logging

from apps.portfolios import api_client, jobs, sync
from apps.portfolios.models import Job, Portfolio, SyncRun

logger = logging.getLogger(__name__)

#: Nom du job de cron : il identifie son historique côté RQ (cf. `config/cron.py`).
CRON_JOB_NAME = "sync_portfolios"
#: Nom du job de cron de la vérification quotidienne de la chaîne.
VERIFY_CRON_JOB_NAME = "verify_ledgers"
#: Délai du lot entier — celui de la file `default` (PRD §6.6).
BATCH_TIMEOUT = 300


def sync_pending_portfolios() -> dict:
    """Le lot planifié : chaque portefeuille actif en `auto_sync`, un `SyncRun` chacun.

    Sans argument : la tâche se suffit à elle-même, le client API se construit ici, dans
    le worker. Un portefeuille qu'un admin est justement en train de synchroniser (job
    `sync` en file ou en cours) est laissé à ce job : inutile de doubler l'appel. Un
    portefeuille qui échoue n'arrête pas le lot et la tâche ne lève jamais : elle rend un
    compte rendu, lisible dans les journaux et dans l'historique de RQ.
    """
    portfolios = sync.pending_portfolios()
    summary = {"portfolios": len(portfolios), "points_added": 0, "partial": 0, "errors": 0}

    try:
        client = api_client.HedgeFundClient()
    except api_client.ApiError as exc:  # token absent : rien à tenter, on le dit
        logger.error("Sync planifiée impossible : %s", exc)
        summary["errors"] = len(portfolios)
        summary["error"] = str(exc)
        return summary

    with client as api:
        _refresh_mandates(api)
        if not portfolios:
            logger.info("Sync planifiée : aucun portefeuille actif en auto_sync")
        for portfolio in portfolios:
            _sync_one(portfolio, api=api, summary=summary)
    logger.info(
        "Sync planifiée : %s portefeuille(s), %s point(s) ajouté(s), %s partiel(s), %s erreur(s)",
        summary["portfolios"],
        summary["points_added"],
        summary["partial"],
        summary["errors"],
    )
    return summary


def verify_all_ledgers() -> dict:
    """La vérification quotidienne de la chaîne (PRD §5.1.3, §9.7) : un `Job` par portefeuille actif.

    La tâche n'appelle pas l'API et ne calcule rien elle-même : elle empile
    `jobs.enqueue_verify` (file `default`, `requested_by=None` — action système, sans
    acteur), le worker joue la vérification. Un portefeuille qui a déjà une vérification en
    file ou en cours n'est pas doublé : son job dira son verdict. Rend un compte rendu ;
    ne lève jamais.
    """
    portfolios = list(Portfolio.objects.filter(is_active=True).order_by("name"))
    summary = {"portfolios": len(portfolios), "queued": 0, "errors": 0}
    for portfolio in portfolios:
        if jobs.active_verify(portfolio) is not None:
            logger.info("Vérification quotidienne : %s a déjà un job, laissé tel quel", portfolio.name)
            continue
        job = jobs.enqueue_verify(portfolio)
        if job.status == Job.Status.ERROR:  # file injoignable : le job le dit déjà
            summary["errors"] += 1
        else:
            summary["queued"] += 1
    logger.info(
        "Vérification quotidienne : %s portefeuille(s), %s job(s) empilé(s), %s erreur(s)",
        summary["portfolios"],
        summary["queued"],
        summary["errors"],
    )
    return summary


def _refresh_mandates(api: api_client.HedgeFundClient) -> None:
    """Relit la liste des mandates, une fois par lot — au mieux : le lot continue sans.

    Le formulaire de déploiement lit la table `Mandate` ; un lot sans portefeuille à
    synchroniser la rafraîchit quand même (c'est avant le premier déploiement qu'elle
    compte le plus).
    """
    try:
        sync.refresh_mandates(api=api)
    except api_client.ApiError as exc:
        logger.warning("Sync planifiée : mandates non rafraîchis : %s", exc)


def _sync_one(portfolio: Portfolio, *, api: api_client.HedgeFundClient, summary: dict) -> None:
    """Un portefeuille du lot : laissé au job admin s'il y en a un, sinon synchronisé."""
    if jobs.active_sync(portfolio) is not None:
        logger.info("Sync planifiée : %s laissé au job admin en cours", portfolio.name)
        return
    try:
        run = sync.sync_portfolio(portfolio, api=api, verify_chain=False)
    except Exception:  # noqa: BLE001 - un portefeuille qui plante ne prive pas les autres du lot
        logger.exception("Sync planifiée : %s a échoué de façon inattendue", portfolio.name)
        summary["errors"] += 1
        return
    if run.status == SyncRun.Status.ERROR:
        summary["errors"] += 1
    elif run.status == SyncRun.Status.PARTIAL:
        summary["partial"] += 1
    summary["points_added"] += run.points_added
