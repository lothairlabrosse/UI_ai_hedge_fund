"""Tags de graphiques : la géométrie SVG calculée côté serveur (PRD §7.5, §7.6).

    {% load charts %}
    <polyline points="{% line_points kpi.spark 120 32 %}" …>
    <polyline points="{% line_points nav_series 600 200 chart_bounds %}" …>
    <polygon  points="{% area_points nav_series 600 200 chart_bounds %}" …>

Les arguments numériques sont ceux du `viewBox` ; `bounds` (facultatif) impose l'échelle
partagée par deux séries (NAV et indice). Aucune valeur n'est calculée dans le gabarit :
les séries viennent de `apps.portfolios.metrics`.
"""

from __future__ import annotations

from django import template

from apps.portfolios import svg

register = template.Library()


@register.simple_tag
def line_points(values, width=600, height=160, bounds=None, padding=2):
    """La polyligne d'une série, prête pour un `<polyline points="…">`."""
    return svg.line_points(values, width=width, height=height, padding=padding, bounds=bounds)


@register.simple_tag
def area_points(values, width=600, height=160, bounds=None, padding=2):
    """La même série refermée sur le bas de la boîte, prête pour un `<polygon points="…">`."""
    return svg.area_points(values, width=width, height=height, padding=padding, bounds=bounds)
