"""Filtres de formatage (locale fr-FR, montants en USD ou EUR — PRD §7.5, §7.7).

    {{ nav|money }}                          → 1 234 567,89 $   (None → —)
    {{ nav|money:portfolio.base_currency }}  → 1 234 567,89 €
    {{ weight|pct }}         → 7,12 %                  (l'entrée est une fraction : 0.0712)
    {{ change|delta }}       → +7,12 % / −2,50 %
    {{ change|delta_dir }}   → up / down / flat        (classe CSS de la pastille)
    {{ qty|num:"0" }}        → 1 250

Les valeurs peuvent être des `float` (JSON de l'API), des `Decimal` ou des chaînes numériques ;
tout passe par `Decimal(str(value))` pour éviter les artefacts binaires (0.1 + 0.2).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

from apps.core.currencies import DEFAULT_CURRENCY, get_currency

register = template.Library()

NARROW_NBSP = "\u202f"  # espace fine insécable (séparateur de milliers fr-FR)
MINUS_SIGN = "\u2212"


def _to_decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _fixed(value: Decimal, decimals: int) -> str:
    """`Decimal` → `1 234,56` (arrondi commercial, virgule décimale, espace fine de milliers)."""
    step = Decimal(1).scaleb(-decimals)
    rounded = value.quantize(step, rounding=ROUND_HALF_UP)
    text = f"{rounded:,.{decimals}f}".replace(",", NARROW_NBSP).replace(".", ",")
    return text.replace("-", MINUS_SIGN)


@register.filter
def num(value, decimals: int = 2) -> str:
    """Nombre nu, séparateur de milliers fr-FR, sans unité."""
    number = _to_decimal(value)
    return "—" if number is None else _fixed(number, int(decimals))


@register.filter
def money(value, currency: str = DEFAULT_CURRENCY) -> str:
    """Montant dans la devise du portefeuille : `1 234 567,89 $` ou `1 234 567,89 €`.

    Le code devise vient du portefeuille (`portfolio.base_currency`) ; sans
    argument, dollar US. Un code inconnu retombe aussi sur le dollar US.
    """
    number = _to_decimal(value)
    if number is None:
        return "—"
    unit = get_currency(currency)
    return f"{_fixed(number, unit.decimals)}{NARROW_NBSP}{unit.symbol}"


@register.filter
def currency_symbol(code) -> str:
    """Le symbole seul d'un code devise : `EUR` → `€` (sélecteurs, en-têtes de colonne)."""
    return get_currency(code).symbol


@register.filter
def pct(value, decimals: int = 2) -> str:
    """Fraction → pourcentage : `0.0712` → `7,12 %` (signe inclus si négatif)."""
    number = _to_decimal(value)
    return "—" if number is None else f"{_fixed(number * 100, int(decimals))}{NARROW_NBSP}%"


@register.filter
def delta(value, decimals: int = 2) -> str:
    """Variation en pourcentage, signe explicite : `0.0712` → `+7,12 %`."""
    number = _to_decimal(value)
    if number is None:
        return "—"
    text = f"{_fixed(number * 100, int(decimals))}{NARROW_NBSP}%"
    return f"+{text}" if number > 0 else text


@register.filter
def delta_dir(value) -> str:
    """Direction d'une variation, pour la classe CSS de la pastille (`up` / `down` / `flat`)."""
    number = _to_decimal(value)
    if number is None or number == 0:
        return "flat"
    return "up" if number > 0 else "down"
