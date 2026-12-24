"""Espace client : le tableau de bord, en lecture seule (PRD §5.2.1, §6.9).

Aucune vue n'appelle l'API ni ne déclenche de job : le client lit la base et la fraîcheur
du dernier sync (`Portfolio.last_synced_at`). Les fragments (`/dashboard/kpis/`,
`/dashboard/equity/`, `/dashboard/positions/`) ne servent qu'à HTMX — ils répondent le
même chose qu'un rechargement complet, en plus léger, et lisent les mêmes paramètres
`?period=`, `?sort=`, `?dir=`.

Un client = un portefeuille : il n'y a pas de sélecteur, et un compte sans portefeuille
voit un état vide plutôt qu'une erreur.
"""

from __future__ import annotations

from collections.abc import Iterable

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from apps.core.currencies import DEFAULT_CURRENCY
from apps.portfolios import metrics
from apps.portfolios.models import LedgerPoint, Portfolio

PAGE_TEMPLATE = "pages/dashboard/dashboard.html"
KPI_TEMPLATE = "pages/dashboard/_kpis.html"
EQUITY_TEMPLATE = "pages/dashboard/_equity.html"
POSITIONS_TEMPLATE = "pages/dashboard/_positions.html"


def _portfolio_of(request: HttpRequest) -> Portfolio | None:
    """Le portefeuille du client connecté (`User.portfolio` est une OneToOne inversée)."""
    return Portfolio.objects.filter(client=request.user).first()


def _points(portfolio: Portfolio | None) -> list[LedgerPoint]:
    """Tout l'historique, dans l'ordre des sessions — trié par l'index unique."""
    return list(portfolio.points.order_by("session")) if portfolio else []


#: Champs toujours présents sur une carte KPI : un gabarit ne teste pas une clé absente.
_KPI_DEFAULTS: dict[str, object] = {
    "value": None,
    "delta": None,
    "note": "",
    "note_value": None,
    "note_kind": "pct",
    "spark": [],
}


def _kpi(**fields: object) -> dict[str, object]:
    """Une carte KPI complète : les champs facultatifs gardent leur valeur par défaut."""
    return {**_KPI_DEFAULTS, **fields}


def _spark(values: Iterable[float | None]) -> list[float]:
    """Une sparkline ne trace que des nombres : les trous (NAV nulle) sont sautés."""
    return [value for value in values if value is not None]


def _kpis(points: list[LedgerPoint], window: list[LedgerPoint]) -> list[dict[str, object]]:
    """Les six cartes du PRD §5.2.1 : NAV, P&L total, P&L séance, drawdown, exposition, cash.

    Chaque carte porte : `label`, `kind` (format de la valeur), `value` (ou `gross`/`net`
    pour l'exposition), `delta` (pastille, facultative), `note` (+ `note_value`/`note_kind`)
    et `spark` (la série de la sparkline). Les sparklines suivent la période choisie ; les
    valeurs, la dernière session.
    """
    point = metrics.latest(points)
    if point is None:
        return []
    navs = [item.nav for item in window]
    amount, fraction = metrics.session_change(points) or (None, None)
    gross = _spark(metrics.gross_exposure(item) for item in window)
    returns = _spark(metrics.returns_series(window))
    return [
        _kpi(
            key="nav",
            label="Valeur nette (NAV)",
            kind="money",
            value=point.nav,
            delta=fraction,
            note=f"séance du {metrics.parse_session(point.session):%d/%m/%Y}",
            spark=navs,
        ),
        _kpi(
            key="total",
            label="P&L total",
            kind="delta",
            value=metrics.total_return(points),
            note=f"depuis le {metrics.parse_session(points[0].session):%d/%m/%Y} · ",
            note_value=point.nav - points[0].nav,
            note_kind="money",
            spark=metrics.normalize(navs),
        ),
        _kpi(
            key="session",
            label="P&L dernière session",
            kind="money",
            value=amount,
            delta=fraction,
            note="vs la séance précédente",
            spark=returns,
        ),
        _kpi(
            key="drawdown",
            label="Drawdown courant",
            kind="pct",
            value=metrics.current_drawdown(points),
            note="pire historique : ",
            note_value=metrics.max_drawdown(points),
            spark=metrics.drawdown_series(window),
        ),
        _kpi(
            key="exposure",
            label="Exposition brute / nette",
            kind="exposure",
            gross=metrics.gross_exposure(point),
            net=metrics.net_exposure(point),
            spark=gross,
        ),
        _kpi(
            key="cash",
            label="Liquidités",
            kind="pct",
            value=metrics.cash_weight(point),
            note="soit ",
            note_value=point.cash,
            note_kind="money",
            spark=_spark(metrics.cash_weight(item) for item in window),
        ),
    ]


def _columns(active: str, direction: str) -> list[dict[str, object]]:
    """Les en-têtes du tableau de positions : colonne active, flèche et sens du prochain clic."""
    columns: list[dict[str, object]] = []
    for key, label, align in metrics.SORT_COLUMNS:
        if key == active:
            arrow = "▼" if direction == "desc" else "▲"
            following = "asc" if direction == "desc" else "desc"
        else:
            arrow = ""
            following = "asc" if key == "ticker" else "desc"
        columns.append({"key": key, "label": label, "align": align, "next": following, "arrow": arrow})
    return columns


def _context(request: HttpRequest) -> dict[str, object]:
    """Tout ce que le tableau de bord affiche, pour la page comme pour ses fragments.

    `points` est l'historique complet (drawdown, exposition et positions ne dépendent pas de
    la période) ; `window` est la fenêtre choisie (courbe, sparklines, performance).
    """
    portfolio = _portfolio_of(request)
    period = metrics.normalize_period(request.GET.get("period"))
    sort = metrics.normalize_sort(request.GET.get("sort"))
    direction = metrics.sort_direction(request.GET.get("dir"), key=sort)
    points = _points(portfolio)
    window = metrics.slice_period(points, period)
    drawdowns = metrics.drawdown_series(window)
    # Le drawdown est recollé à chaque point de la courbe : un seul tableau à parcourir
    # dans le gabarit (table accessible) et un seul JSON pour les graphiques.
    series = [
        {**point_of_curve, "drawdown": drawdowns[index]}
        for index, point_of_curve in enumerate(metrics.equity_series(window))
    ]
    point = metrics.latest(points)
    rows = metrics.sort_rows(metrics.position_rows(points), sort, direction)
    nav_series = [item["nav"] for item in series]
    benchmark_series = [item["benchmark"] for item in series]
    # NAV et indice partagent la même échelle verticale : sans ça, chaque courbe serait
    # étirée sur son propre min/max et la comparaison serait fausse.
    every_value = nav_series + benchmark_series

    return {
        "portfolio": portfolio,
        "currency": portfolio.base_currency if portfolio else DEFAULT_CURRENCY,
        "period": period,
        "periods": metrics.PERIODS,
        "sort": sort,
        "direction": direction,
        "columns": _columns(sort, direction),
        "points_count": len(points),
        "last_session": point.session if point else None,
        "kpis": _kpis(points, window),
        "has_history": len(window) >= 2,
        "has_points": point is not None,
        "benchmark": point.benchmark if point else "",
        "benchmark_return": metrics.benchmark_return(window),
        "window_return": metrics.total_return(window),
        "curve": series,
        "nav_series": nav_series,
        "benchmark_series": benchmark_series,
        "chart_bounds": (min(every_value), max(every_value)) if every_value else None,
        "drawdown_series": drawdowns,
        "drawdown_bounds": (min(drawdowns, default=0.0), 0.0),
        "rows": rows,
        "cash_weight": metrics.cash_weight(point) if point else None,
    }


# --- Tableau de bord (PRD §5.2.1) --------------------------------------------


@login_required
@require_GET
def dashboard(request: HttpRequest) -> HttpResponse:
    """`/dashboard/` — la page complète : en-tête, période, KPI, courbe, positions."""
    return render(request, PAGE_TEMPLATE, _context(request))


@login_required
@require_GET
def dashboard_kpis(request: HttpRequest) -> HttpResponse:
    """Fragment `#kpis` — rechargé seul toutes les 30 s par HTMX (lecture de la base)."""
    return render(request, KPI_TEMPLATE, _context(request))


@login_required
@require_GET
def dashboard_equity(request: HttpRequest) -> HttpResponse:
    """Fragment `#equity` — la courbe NAV vs indice et son drawdown."""
    return render(request, EQUITY_TEMPLATE, _context(request))


@login_required
@require_GET
def dashboard_positions(request: HttpRequest) -> HttpResponse:
    """Fragment `#positions` — la table des positions, triée côté serveur."""
    return render(request, POSITIONS_TEMPLATE, _context(request))
