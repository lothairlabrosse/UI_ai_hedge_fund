"""Les devises que l'interface sait formater — PRD §7.7, Q7.

Un portefeuille peut être américain (USD), français (CAC 40, EUR) ou les deux à
la fois. Les montants arrivent de l'API déjà dans la devise du fonds : l'UI ne
convertit jamais, elle choisit le symbole et le nombre de décimales.

`CURRENCY_CHOICES` et `DEFAULT_CURRENCY` sont ce que `Portfolio.base_currency`
(CharField, jalon S1) attend ; `get_currency()` ne lève jamais : un code vide
ou inconnu retombe sur le dollar US.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_CURRENCY = "USD"


@dataclass(frozen=True)
class Currency:
    """Une devise telle que l'interface l'écrit : code ISO, symbole, décimales."""

    code: str
    symbol: str
    name: str
    decimals: int = 2


CURRENCIES: dict[str, Currency] = {
    "USD": Currency("USD", "$", "Dollar US"),
    "EUR": Currency("EUR", "€", "Euro"),
}

CODES: tuple[str, ...] = tuple(CURRENCIES)

CURRENCY_CHOICES: tuple[tuple[str, str], ...] = tuple(
    (currency.code, f"{currency.name} ({currency.symbol})") for currency in CURRENCIES.values()
)


def get_currency(code: object) -> Currency:
    """La devise demandée ; un code vide ou inconnu retombe sur le dollar US."""
    return CURRENCIES.get(str(code or "").strip().upper(), CURRENCIES[DEFAULT_CURRENCY])
