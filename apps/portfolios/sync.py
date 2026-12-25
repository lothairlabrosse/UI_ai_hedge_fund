"""Synchronisation des portefeuilles depuis l'API (PRD §6.5).

`sync_portfolio` fait le travail d'**un** portefeuille : la fiche du fonds
(`GET /api/paper/funds/{name}`), le ledger incrémental (`?since=` la dernière session
connue, inclusif côté API), l'écriture idempotente des `LedgerPoint` (la contrainte
`UNIQUE(portfolio, session)` interdit le doublon), puis le `SyncRun` et
`Portfolio.last_synced_at`. La même fiche dit le kill-switch et le runner :
`store_fund_state` les recopie sur le portefeuille (`api_halted`, `api_running`) — appelée
par la sync comme par les actions `halt`, `resume` et `tick`, qui reçoivent la même
réponse de l'API (`FundSummary`).

Trois issues, toutes tracées :

- `ok` — points ajoutés, chaîne complète, nombre de sessions conforme à l'API ;
- `partial` — les points sont écrits mais quelque chose cloche : chaîne d'empreintes
  rompue (`verify_chain=True`) ou ledger plus court que `sessions` côté API ;
- `error` — l'API a refusé ou n'a pas répondu : rien n'est écrit, `last_synced_at` ne
  bouge pas (la fraîcheur affichée reste celle du dernier sync réussi).

Une sync n'écrit pas dans le journal d'audit : planifiée, c'est une action système dont
`SyncRun` est la trace ; déclenchée par un admin (bouton « Synchroniser maintenant »),
c'est le `Job` qui porte l'entrée `AuditLog` et le demandeur.

`refresh_mandates` est le pendant pour la liste des mandates (`GET /api/paper/mandates`) :
une table `Mandate` recopiée à chaque lot de synchro planifiée et à chaque sync admin — le
formulaire de déploiement (`/admin/portefeuilles/deployer/`) la lit sans appeler l'API.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.portfolios import api_client
from apps.portfolios.models import LedgerPoint, Mandate, Portfolio, SyncRun

logger = logging.getLogger(__name__)


def pending_portfolios() -> list[Portfolio]:
    """Les portefeuilles que la sync planifiée prend : actifs, en `auto_sync`."""
    return list(Portfolio.objects.filter(is_active=True, auto_sync=True).order_by("name"))


def last_session(portfolio: Portfolio) -> str | None:
    """La dernière session connue en base — le curseur du ledger incrémental."""
    return portfolio.points.order_by("-session").values_list("session", flat=True).first()


def store_fund_state(portfolio: Portfolio, fund: api_client.FundSummary) -> Portfolio:
    """Recopie sur le portefeuille ce que l'API dit du fonds : kill-switch et runner.

    `api_halted` garde la raison telle que l'API l'écrit (vide = le fonds peut trader),
    `api_running` dit qu'un runner tient le fonds. Rien n'est interprété : ce sont les
    champs `halted` et `running` de `FundSummary`, tels quels.
    """
    portfolio.api_halted = (fund.halted or "")[:200]
    portfolio.api_running = fund.running
    portfolio.save(update_fields=["api_halted", "api_running", "updated_at"])
    return portfolio


def refresh_mandates(*, api: api_client.HedgeFundClient) -> int:
    """Recopie en base la liste des mandates de l'API (`GET /api/paper/mandates`).

    Le formulaire de déploiement lit cette table : aucune vue n'appelle l'API. Un mandate
    disparu côté API disparaît d'ici (`delete`), un mandate illisible reste listé avec sa
    raison (`error`) — l'admin voit ce qui ne se déploie pas. Rend le nombre de mandates
    déployables ; lève `ApiError` si l'API ne répond pas (l'appelant décide : un lot de
    synchro continue sans mandates, le job de sync le note et continue).
    """
    entries = api.list_mandates()
    now = timezone.now()
    names: list[str] = []
    for entry in entries:
        Mandate.objects.update_or_create(
            name=entry.name,
            defaults={
                "path": entry.path[:255],
                "spec": entry.spec,
                "error": (entry.error or "")[:255],
                "synced_at": now,
            },
        )
        names.append(entry.name)
    Mandate.objects.exclude(name__in=names).delete()
    valid = sum(1 for entry in entries if not entry.error)
    logger.info("Mandates : %s enregistré(s), dont %s déployable(s)", len(entries), valid)
    return valid


def chain_break(rows: Sequence[LedgerPoint]) -> str | None:
    """Vérifie que chaque point chaîne sur le précédent ; renvoie le message de rupture.

    Les `rows` sont les points **neufs**, dans l'ordre chronologique, et `prev_hash`
    du premier doit égaler le `hash` du dernier point déjà en base (ou être vide si la
    chaîne commence là). Une rupture ne bloque pas l'écriture : elle se raconte.
    """
    previous_hash = _stored_tail_hash(rows)
    for row in rows:
        if previous_hash is not None and row.prev_hash != previous_hash:
            return (
                f"chaîne d'empreintes rompue à la session {row.session} : "
                f"prev_hash {row.prev_hash or '—'} ≠ hash précédent {previous_hash}"
            )
        previous_hash = row.hash
    return None


def _stored_tail_hash(rows: Sequence[LedgerPoint]) -> str | None:
    """Le `hash` du dernier point en base avant ces `rows` (`None` si la chaîne naît ici)."""
    if not rows:
        return None
    tail = (
        LedgerPoint.objects.filter(portfolio_id=rows[0].portfolio_id, session__lt=rows[0].session)
        .order_by("-session")
        .values_list("hash", flat=True)
        .first()
    )
    return tail


def sync_portfolio(
    portfolio: Portfolio, *, api: api_client.HedgeFundClient, verify_chain: bool = False
) -> SyncRun:
    """Synchronise un portefeuille et renvoie le `SyncRun` qui en rend compte."""
    run = SyncRun.objects.create(portfolio=portfolio)
    try:
        fund = api.get_fund(portfolio.name)
        ledger = api.get_ledger(portfolio.name, since=last_session(portfolio))
    except api_client.ApiError as exc:
        logger.warning("Sync %s : %s", portfolio.name, exc)
        return _finish(run, SyncRun.Status.ERROR, error=str(exc))

    fresh = _new_rows(portfolio, ledger.points)
    problem = chain_break(fresh) if verify_chain else None
    with transaction.atomic():
        if fresh:
            LedgerPoint.objects.bulk_create(fresh, ignore_conflicts=True)
        stored = portfolio.points.count()
        if stored != fund.sessions:
            mismatch = f"l'API compte {fund.sessions} session(s), le ledger en a {stored}"
            problem = f"{problem} ; {mismatch}" if problem else mismatch
        store_fund_state(portfolio, fund)
        portfolio.last_synced_at = timezone.now()
        portfolio.save(update_fields=["last_synced_at", "updated_at"])
        status = SyncRun.Status.PARTIAL if problem else SyncRun.Status.OK
        run = _finish(run, status, points_added=len(fresh), error=problem or "")
    logger.info("Sync %s : %s, %s point(s) ajouté(s)", portfolio.name, run.status, run.points_added)
    return run


def _finish(run: SyncRun, status: str, *, points_added: int = 0, error: str = "") -> SyncRun:
    """Clôt le `SyncRun` : statut, compteur, message, horodatage de fin."""
    run.status = status
    run.points_added = points_added
    run.error = error
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "points_added", "error", "finished_at"])
    return run


def _new_rows(portfolio: Portfolio, points: Sequence[api_client.LedgerPoint]) -> list[LedgerPoint]:
    """Les points de l'API qui ne sont pas encore en base, dans l'ordre reçu (chronologique)."""
    known = set(portfolio.points.values_list("session", flat=True))
    return [_to_row(portfolio, point) for point in points if point.session not in known]


def _to_row(portfolio: Portfolio, point: api_client.LedgerPoint) -> LedgerPoint:
    """Un point de l'API vers sa ligne Django (montants en `Decimal`, jamais en flottant)."""
    return LedgerPoint(
        portfolio=portfolio,
        session=point.session,
        nav=Decimal(str(point.nav)),
        cash=Decimal(str(point.cash)),
        benchmark=point.benchmark,
        benchmark_close=Decimal(str(point.benchmark_close)),
        rebalance=point.rebalance,
        positions=dict(point.positions),
        marks=dict(point.marks),
        prev_hash=point.prev_hash or None,
        hash=point.hash,
    )
