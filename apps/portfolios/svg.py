"""Géométrie SVG des sparklines et de la courbe (rendu serveur, PRD §7.5).

Les bibliothèques de graphiques (Lightweight Charts, ECharts) ne sont pas encore
vendorisées : la courbe est un `<svg>` calculé ici, sans JavaScript ni CDN — même CSP,
même thème (les couleurs viennent des classes `stroke-accent`, `fill-down/10`…). Les
mêmes données sont publiées dans la page (`{{ chart|json_script }}`) pour que la couche
JS prenne le relais sans toucher aux vues ni aux calculs.

Deux fonctions pures, qui renvoient des listes de coordonnées `x,y` dans un `viewBox`
`0..width × 0..height` :

    line_points([100, 104, 102])   → "2.0,158.0 298.0,2.0 598.0,80.0"
    area_points([100, 104, 102])   → les mêmes + retour par la ligne de base
"""

from __future__ import annotations

from collections.abc import Sequence

Point = tuple[float, float]
Bounds = tuple[float, float]


def _scaled(
    values: Sequence[float],
    width: float,
    height: float,
    padding: float,
    bounds: Bounds | None = None,
) -> list[Point]:
    """Les valeurs placées dans la boîte : X réparti régulièrement, Y proportionnel.

    `bounds` = `(bas, haut)` impose l'échelle : deux séries qui la partagent (la NAV et son
    indice) restent comparables, chacune n'étant plus étirée sur son propre min/max.
    """
    numbers = [float(value) for value in values]
    if len(numbers) < 2:
        return []
    low, high = (float(bounds[0]), float(bounds[1])) if bounds else (min(numbers), max(numbers))
    span = high - low
    usable_width = max(width - 2 * padding, 0.0)
    usable_height = max(height - 2 * padding, 0.0)
    step = usable_width / (len(numbers) - 1)

    def vertical(value: float) -> float:
        if span == 0:  # série plate : une ligne au milieu, pas une division par zéro
            return height / 2
        return padding + usable_height * (high - value) / span

    return [(padding + index * step, vertical(value)) for index, value in enumerate(numbers)]


def _text(points: Sequence[Point]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def line_points(
    values: Sequence[float],
    width: float = 600.0,
    height: float = 160.0,
    padding: float = 2.0,
    bounds: Bounds | None = None,
) -> str:
    """La polyligne d'une série (`<polyline points="…">`). Vide si moins de deux points."""
    return _text(_scaled(values, width, height, padding, bounds))


def area_points(
    values: Sequence[float],
    width: float = 600.0,
    height: float = 160.0,
    padding: float = 2.0,
    bounds: Bounds | None = None,
) -> str:
    """Le même tracé refermé sur le bas de la boîte (`<polygon points="…">`), pour l'aire."""
    points = _scaled(values, width, height, padding, bounds)
    if not points:
        return ""
    baseline = [(points[-1][0], height), (points[0][0], height)]
    return _text([*points, *baseline])
