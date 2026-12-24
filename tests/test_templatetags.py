"""Filtres de formatage `apps.core.templatetags.ui` (locale fr-FR, montants USD et EUR)."""

from __future__ import annotations

from decimal import Decimal

from apps.core.templatetags.ui import currency_symbol, delta, delta_dir, money, num, pct

NNBSP = "\u202f"
MINUS = "\u2212"


def test_money_uses_french_thousands_and_us_dollar():
    assert money(1234567.891) == f"1{NNBSP}234{NNBSP}567,89{NNBSP}$"
    assert money(Decimal("1000")) == f"1{NNBSP}000,00{NNBSP}$"
    assert money("42.5") == f"42,50{NNBSP}$"
    assert money(None) == "—"
    assert money("pas un nombre") == "—"


def test_money_speaks_euro_when_the_portfolio_does():
    assert money(1234.5, "EUR") == f"1{NNBSP}234,50{NNBSP}€"
    assert money(Decimal("-42"), "eur") == f"{MINUS}42,00{NNBSP}€"
    assert money(0, "EUR") == f"0,00{NNBSP}€"


def test_an_unknown_currency_falls_back_to_the_dollar():
    assert money(10, "ZZZ") == f"10,00{NNBSP}$"
    assert money(10, "") == f"10,00{NNBSP}$"
    assert money(10, None) == f"10,00{NNBSP}$"


def test_currency_symbol_reads_a_code():
    assert currency_symbol("USD") == "$"
    assert currency_symbol("eur") == "€"
    assert currency_symbol(None) == "$"


def test_num_is_a_bare_number():
    assert num(1250) == f"1{NNBSP}250,00"
    assert num(1250, "0") == f"1{NNBSP}250"


def test_pct_takes_a_fraction():
    assert pct(0.0712) == f"7,12{NNBSP}%"
    assert pct(-0.025) == f"{MINUS}2,50{NNBSP}%"
    assert pct(None) == "—"


def test_delta_shows_an_explicit_sign():
    assert delta(0.0712) == f"+7,12{NNBSP}%"
    assert delta(-0.025) == f"{MINUS}2,50{NNBSP}%"
    assert delta(0) == f"0,00{NNBSP}%"


def test_delta_dir_drives_the_badge_colour():
    assert delta_dir(0.01) == "up"
    assert delta_dir(-0.01) == "down"
    assert delta_dir(0) == "flat"
    assert delta_dir(None) == "flat"
