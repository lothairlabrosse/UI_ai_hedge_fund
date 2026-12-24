"""Calculs du tableau de bord (PRD §6.7) : fonctions pures sur `list[LedgerPoint]`.

Rien ici ne lit la base : la vue passe les points triés par session (croissant) et reçoit
des nombres. Les montants restent des `Decimal` (le filtre `money` du gabarit les formate
exactement) ; les ratios, indices et pondérations sont des `float` (ils partent en JSON
dans les graphiques).

Conventions : une « variation » est une fraction (`0.0712` = +7,12 %), un drawdown est
négatif (`-0.12` = 12 % sous le sommet). Une période se mesure depuis la **dernière
session connue**, pas depuis aujourd'hui : une base non synchronisée depuis une semaine
montre quand même fidèlement sa dernière semaine.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from apps.portfolios.models import LedgerPoint

PERIODS: tuple[tuple[str, str], ...] = (
    ("ALL", "Tout"),
    ("1M", "1M"),
    ("3M", "3M"),
    ("6M", "6M"),
    ("YTD", "YTD"),
    ("1A", "1A"),
)
DEFAULT_PERIOD = "ALL"
PERIOD_CODES = frozenset(code for code, _ in PERIODS)

#: Durée en jours des périodes glissantes (la date de référence est la dernière session).
_PERIOD_DAYS = {"1M": 31, "3M": 92, "6M": 183, "1A": 366}

#: Colonnes triables du tableau de positions (`?sort=`), dans l'ordre d'affichage.
SORT_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("ticker", "Ticker", "left"),
    ("shares", "Parts", "right"),
    ("mark", "Cours", "right"),
    ("value", "Valeur", "right"),
    ("weight", "Poids", "right"),
    ("change", "Δ séance", "right"),
    ("contribution", "Contribution", "right"),
)
SORT_KEYS = tuple(key for key, _, _ in SORT_COLUMNS)
DEFAULT_SORT = "weight"


def normalize_period(value: object) -> str:
    """La période demandée si elle existe, sinon `ALL` — un `?period=` bricolé ne lève pas."""
    key = str(value or "").strip().upper()
    return key if key in PERIOD_CODES else DEFAULT_PERIOD


def normalize_sort(value: object) -> str:
    """La colonne de tri demandée si elle existe, sinon `weight`."""
    key = str(value or "").strip().lower()
    return key if key in SORT_KEYS else DEFAULT_SORT


def sort_direction(value: object, *, key: str = DEFAULT_SORT) -> str:
    """`asc` / `desc` depuis l'URL ; sans indication, le texte monte et les nombres descendent."""
    direction = str(value or "").strip().lower()
    if direction in {"asc", "desc"}:
        return direction
    return "asc" if key == "ticker" else "desc"


def parse_session(session: str) -> date:
    """`AAAA-MM-JJ` ou `AAAA-MM-JJTHH:MM:SS` → `date` (une session par jour au plus)."""
    return date.fromisoformat(str(session)[:10])


def slice_period(points: Sequence[LedgerPoint], period: str = DEFAULT_PERIOD) -> list[LedgerPoint]:
    """Les points de la période demandée, fenêtre fermée sur la dernière session connue."""
    period = normalize_period(period)
    points = list(points)
    if period == DEFAULT_PERIOD or not points:
        return points
    end = parse_session(points[-1].session)
    start = date(end.year, 1, 1) if period == "YTD" else end - timedelta(days=_PERIOD_DAYS[period])
    return [point for point in points if parse_session(point.session) >= start]


def _dec(value: Any) -> Decimal:
    """JSON (float, int, str) ou `Decimal` → `Decimal`, sans artefact binaire."""
    if value is None or value == "":
        return Decimal(0)
    return value if isinstance(value, Decimal) else Decimal(str(value))


def latest(points: Sequence[LedgerPoint]) -> LedgerPoint | None:
    """Le dernier point du ledger — la photo du portefeuille."""
    return points[-1] if points else None


# --- Performance -------------------------------------------------------------


def returns_series(points: Sequence[LedgerPoint]) -> list[float | None]:
    """Rendement de chaque session vs la précédente (le premier point n'en a pas)."""
    series: list[float | None] = []
    for index, point in enumerate(points):
        if index == 0:
            series.append(None)
            continue
        previous = _dec(points[index - 1].nav)
        series.append(float(_dec(point.nav) / previous - 1) if previous else None)
    return series


def total_return(points: Sequence[LedgerPoint]) -> float | None:
    """`nav / capital - 1` depuis l'origine du ledger ; `None` avant deux points.

    Le capital du mandat n'est pas stocké en base : le premier point du ledger en tient
    lieu (la première session est réputée valoir le capital de départ).
    """
    if len(points) < 2:
        return None
    first = _dec(points[0].nav)
    return float(_dec(points[-1].nav) / first - 1) if first else None


def benchmark_return(points: Sequence[LedgerPoint]) -> float | None:
    """La performance de l'indice de référence sur les mêmes points."""
    if len(points) < 2:
        return None
    first = _dec(points[0].benchmark_close)
    return float(_dec(points[-1].benchmark_close) / first - 1) if first else None


def session_change(points: Sequence[LedgerPoint]) -> tuple[Decimal, float] | None:
    """`(montant, fraction)` de la dernière session vs la précédente ; `None` si < 2 points."""
    if len(points) < 2:
        return None
    previous = _dec(points[-2].nav)
    amount = _dec(points[-1].nav) - previous
    return amount, (float(amount / previous) if previous else 0.0)


def normalize(values: Sequence[Any], base: float = 100.0) -> list[float]:
    """Une série ramenée à `base` au premier point (comparaison NAV / indice)."""
    numbers = [_dec(value) for value in values]
    if not numbers:
        return []
    origin = numbers[0]
    if not origin:
        return [float(base)] * len(numbers)
    scale = _dec(base)
    return [float(number / origin * scale) for number in numbers]


def equity_series(points: Sequence[LedgerPoint], base: float = 100.0) -> list[dict[str, Any]]:
    """La courbe prête pour le graphique : NAV et indice normalisés, session par session."""
    navs = normalize([point.nav for point in points], base)
    closes = normalize([point.benchmark_close for point in points], base)
    return [
        {
            "session": point.session,
            "date": parse_session(point.session).isoformat(),
            "nav": navs[index],
            "benchmark": closes[index],
        }
        for index, point in enumerate(points)
    ]


# --- Risque ------------------------------------------------------------------


def drawdown_series(points: Sequence[LedgerPoint]) -> list[float]:
    """`nav / plus haut connu - 1` à chaque session (négatif ou nul)."""
    series: list[float] = []
    peak = Decimal(0)
    for point in points:
        nav = _dec(point.nav)
        peak = nav if nav > peak else peak
        series.append(float(nav / peak - 1) if peak else 0.0)
    return series


def current_drawdown(points: Sequence[LedgerPoint]) -> float | None:
    """Le drawdown de la dernière session, depuis le plus haut de tout l'historique."""
    series = drawdown_series(points)
    return series[-1] if series else None


def max_drawdown(points: Sequence[LedgerPoint]) -> float | None:
    """Le pire drawdown de l'historique (négatif) — la jauge du bandeau risque."""
    series = drawdown_series(points)
    return min(series) if series else None


# --- Exposition & positions ---------------------------------------------------


def weights(point: LedgerPoint) -> dict[str, float]:
    """Poids de chaque position non nulle : `parts × cours / nav` (le cash n'y est pas)."""
    nav = _dec(point.nav)
    if not nav:
        return {}
    marks = point.marks or {}
    return {
        ticker: float(_dec(shares) * _dec(marks.get(ticker)) / nav)
        for ticker, shares in sorted((point.positions or {}).items())
        if _dec(shares)
    }


def cash_weight(point: LedgerPoint) -> float | None:
    """`cash / nav` — ce que le fonds garde en liquidités."""
    nav = _dec(point.nav)
    return float(_dec(point.cash) / nav) if nav else None


def gross_exposure(point: LedgerPoint) -> float | None:
    """`Σ|parts × cours| / nav` : le levier brut, long et short confondus."""
    if not _dec(point.nav):
        return None
    return float(sum(abs(weight) for weight in weights(point).values()))


def net_exposure(point: LedgerPoint) -> float | None:
    """`Σ(parts × cours) / nav` : l'exposition directionnelle."""
    if not _dec(point.nav):
        return None
    return float(sum(weights(point).values()))


def position_rows(points: Sequence[LedgerPoint]) -> list[dict[str, Any]]:
    """Le tableau des positions : la dernière session, comparée à la précédente.

    Une ligne par position **non nulle** de la dernière session : parts (signées), cours,
    valeur, poids, variation du cours et contribution (`poids × variation`). `bar` (0-100)
    est la largeur relative de la barre de poids, la plus grosse ligne à 100.
    """
    point = latest(points)
    if point is None:
        return []
    previous_marks = (points[-2].marks or {}) if len(points) >= 2 else {}
    marks = point.marks or {}
    weights_by_ticker = weights(point)

    rows: list[dict[str, Any]] = []
    for ticker, shares in sorted((point.positions or {}).items()):
        quantity = _dec(shares)
        if not quantity:
            continue
        mark = _dec(marks.get(ticker))
        weight = weights_by_ticker.get(ticker, 0.0)
        mark_before = _dec(previous_marks.get(ticker))
        change = float(mark / mark_before - 1) if previous_marks and mark_before else None
        rows.append(
            {
                "ticker": ticker,
                "side": "long" if quantity > 0 else "short",
                "shares": quantity,
                "mark": mark,
                "value": quantity * mark,
                "weight": weight,
                "change": change,
                "contribution": weight * change if change is not None else None,
            }
        )

    biggest = max((abs(row["weight"]) for row in rows), default=0.0)
    for row in rows:
        row["bar"] = abs(row["weight"]) / biggest * 100 if biggest else 0.0
    return rows


def sort_rows(
    rows: Sequence[dict[str, Any]], key: str = DEFAULT_SORT, direction: str = "desc"
) -> list[dict[str, Any]]:
    """Tri stable sur une colonne ; clé inconnue → `weight`, valeurs `None` reléguées en fin."""
    key = normalize_sort(key)
    filled = [row for row in rows if row.get(key) is not None]
    empty = [row for row in rows if row.get(key) is None]

    def order(row: dict[str, Any]) -> Any:
        value = row[key]
        return value.lower() if isinstance(value, str) else value

    return sorted(filled, key=order, reverse=direction == "desc") + empty
