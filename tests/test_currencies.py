"""Le registre des devises `apps.core.currencies` (PRD §7.7, Q7)."""

from __future__ import annotations

from apps.core.currencies import CODES, CURRENCIES, CURRENCY_CHOICES, DEFAULT_CURRENCY, get_currency


def test_the_two_currencies_are_served():
    assert CODES == ("USD", "EUR")
    assert CURRENCIES["USD"].symbol == "$" and CURRENCIES["EUR"].symbol == "€"
    assert all(currency.decimals == 2 for currency in CURRENCIES.values())


def test_get_currency_is_case_insensitive_and_never_raises():
    assert get_currency("eur").code == "EUR"
    assert get_currency("  eur ").code == "EUR"
    assert get_currency(None).code == DEFAULT_CURRENCY
    assert get_currency("").code == DEFAULT_CURRENCY
    assert get_currency("GBP").code == DEFAULT_CURRENCY


def test_the_choices_are_what_portfolio_base_currency_expects():
    assert DEFAULT_CURRENCY == "USD"
    assert CURRENCY_CHOICES == (("USD", "Dollar US ($)"), ("EUR", "Euro (€)"))
