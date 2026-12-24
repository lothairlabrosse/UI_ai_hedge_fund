"""Tâche planifiée de synchronisation (PRD §6.5, §9.7).

Le planificateur (celui de RQ : `manage.py rqcron config.cron`, déclaré par
`config/cron.py`) n'appelle **pas** l'API lui-même : il empile `sync_pending_portfolios`
sur la file `default` au rythme de `SCHEDULER_SYNC_INTERVAL` (15 min par défaut), et
c'est le worker (`manage.py rqworker default long`) qui la joue — lui seul détient
`HEDGE_FUND_API_TOKEN`.

Ce que la tâche laisse derrière elle : des `SyncRun` (un par portefeuille actif en
`auto_sync`) et `Portfolio.last_synced_at`. Rien d'autre — pas de `Job`, pas d'acteur,
pas d'entrée d'audit : c'est une action système, le `SyncRun` en est la trace (à la
différence du bouton « Synchroniser maintenant », §5.1.3). `verify_chain=False` : la
chaîne d'empreintes se vérifie à part, quotidiennement (§9.7) ; inutile d'en payer le
coût toutes les 15 minutes.
"""

from __future__ import annotations

import logging

from apps.portfolios import api_client, jobs, sync
from apps.portfolios.models import Portfolio, SyncRun

logger = logging.getLogger(__name__)

#: Nom du job de cron : il identifie son historique côté RQ (cf. `config/cron.py`).
CRON_JOB_NAME = "sync_portfolios"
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
    if not portfolios:
        logger.info("Sync planifiée : aucun portefeuille actif en auto_sync")
        return summary

    try:
        client = api_client.HedgeFundClient()
    except api_client.ApiError as exc:  # token absent : rien à tenter, on le dit
        logger.error("Sync planifiée impossible : %s", exc)
        summary["errors"] = len(portfolios)
        summary["error"] = str(exc)
        return summary

    with client as api:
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
