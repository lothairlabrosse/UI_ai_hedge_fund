"""Tableau de bord client (PRD §5.2.1, §6.9) : lecture seule, base uniquement, fragments HTMX.

Un client = un portefeuille : il voit le sien, jamais celui d'un autre, et aucune vue ne
déclenche quoi que ce soit (ni appel API, ni job, ni POST).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.portfolios.models import LedgerPoint, Portfolio

pytestmark = pytest.mark.django_db

User = get_user_model()
NBSP = "\u202f"  # espace fine insécable du formatage fr-FR


@pytest.fixture
def portfolio(client_user):
    return Portfolio.objects.create(
        name="momentum-cac40",
        display_name="Momentum CAC 40",
        base_currency="EUR",
        client=client_user,
        last_synced_at=timezone.now() - timedelta(minutes=4),
    )


@pytest.fixture
def points(portfolio):
    """Deux sessions : le livre d'hier et celui d'aujourd'hui (avec une ligne soldée)."""
    LedgerPoint.objects.bulk_create(
        [
            LedgerPoint(
                portfolio=portfolio,
                session="2026-01-05",
                nav=Decimal("10000"),
                cash=Decimal("4000"),
                benchmark="CAC",
                benchmark_close=Decimal("7500"),
                positions={"AAA": 50, "BBB": -20},
                marks={"AAA": 100, "BBB": 50},
            ),
            LedgerPoint(
                portfolio=portfolio,
                session="2026-01-06",
                nav=Decimal("11000"),
                cash=Decimal("4200"),
                benchmark="CAC",
                benchmark_close=Decimal("7650"),
                positions={"AAA": 50, "BBB": -20, "ZERO": 0},
                marks={"AAA": 110, "BBB": 45, "ZERO": 10},
            ),
        ]
    )
    return list(portfolio.points.order_by("session"))


@pytest.fixture
def logged_client(client, client_user):
    """Le client de test connecté sur son compte."""
    client.force_login(client_user)
    return client


# --- Accès & lecture seule ----------------------------------------------------


@pytest.mark.parametrize("name", ["dashboard", "dashboard_kpis", "dashboard_equity", "dashboard_positions"])
def test_an_anonymous_visitor_is_sent_to_the_login_page(client, name):
    response = client.get(reverse(name))

    assert response.status_code == 302
    assert response.headers["Location"].startswith(reverse("login"))


def test_the_dashboard_only_answers_get(logged_client, portfolio, points):
    assert logged_client.post(reverse("dashboard")).status_code == 405


def test_the_client_space_never_offers_an_action(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode().lower()

    for forbidden in ("synchroniser", "hx-post", "hx-delete", "refresh"):
        assert forbidden not in body


def test_the_dashboard_never_calls_the_api(logged_client, portfolio, points, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("une vue client ne doit jamais appeler l'API")

    monkeypatch.setattr("httpx.Client.send", boom)

    assert logged_client.get(reverse("dashboard")).status_code == 200


# --- En-tête & fraîcheur ------------------------------------------------------


def test_the_header_names_the_portfolio_and_its_freshness(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    assert "Momentum CAC 40" in body
    assert "Dernière session" in body and "2026-01-06" in body
    assert "synchronisé il y a 4" in body


def test_a_never_synced_portfolio_says_so(logged_client, portfolio, points):
    portfolio.last_synced_at = None
    portfolio.save(update_fields=["last_synced_at"])

    body = logged_client.get(reverse("dashboard")).content.decode()

    assert "jamais synchronisé" in body


def test_the_period_selector_offers_the_six_periods(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    for label in ("Tout", "1M", "3M", "6M", "YTD", "1A"):
        assert f">{label}</a>" in body
    assert f'href="{reverse("dashboard")}?period=ALL"' in body


# --- Bloc KPI -----------------------------------------------------------------


def test_the_kpis_carry_nav_session_change_and_total_return(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    assert f"11{NBSP}000,00{NBSP}€" in body  # NAV dans la devise du portefeuille
    assert f"1{NBSP}000,00{NBSP}€" in body  # P&L de la dernière session
    assert f"+10,00{NBSP}%" in body  # +10 % sur la session comme depuis l'origine
    assert "Valeur nette (NAV)" in body
    assert "Drawdown courant" in body
    assert "Exposition brute / nette" in body


def test_the_kpis_show_exposure_cash_and_drawdown(logged_client, portfolio, points):
    context = logged_client.get(reverse("dashboard")).context
    cards = {card["key"]: card for card in context["kpis"]}

    assert list(cards) == ["nav", "total", "session", "drawdown", "exposure", "cash"]
    # AAA 5 500 − BBB 900 = 4 600 sur 11 000 de NAV.
    assert cards["exposure"]["gross"] == pytest.approx(0.5 + 900 / 11000)
    assert cards["exposure"]["net"] == pytest.approx((5500 - 900) / 11000)
    assert cards["cash"]["value"] == pytest.approx(4200 / 11000)
    assert cards["drawdown"]["value"] == pytest.approx(0.0)


def test_each_kpi_card_renders_a_sparkline(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    assert body.count("<polyline") >= 5
    assert 'viewBox="0 0 120 32"' in body


def test_the_amounts_follow_the_portfolio_currency(client, portfolio, points):
    usd_client = User.objects.create_user(email="usd@example.com", password="mot-de-passe-de-test-5")
    portfolio.client = usd_client
    portfolio.base_currency = "USD"
    portfolio.save(update_fields=["client", "base_currency"])
    client.force_login(usd_client)

    body = client.get(reverse("dashboard")).content.decode()

    assert f"11{NBSP}000,00{NBSP}$" in body
    assert "€" not in body


# --- Courbe -------------------------------------------------------------------


def test_the_curve_is_drawn_as_svg_and_published_for_the_js_charts(logged_client, portfolio, points):
    response = logged_client.get(reverse("dashboard"))
    body = response.content.decode()
    curve = response.context["curve"]

    assert [item["nav"] for item in curve] == [pytest.approx(100.0), pytest.approx(110.0)]
    assert curve[1]["benchmark"] == pytest.approx(102.0)
    assert curve[1]["drawdown"] == pytest.approx(0.0)
    # NAV et indice partagent la même échelle verticale, sinon la comparaison mentirait.
    assert response.context["chart_bounds"] == (pytest.approx(100.0), pytest.approx(110.0))
    assert response.context["drawdown_bounds"] == (pytest.approx(0.0), pytest.approx(0.0))
    assert body.count("<polygon") >= 2  # aire de la NAV + aire du drawdown
    assert 'id="chart-equity"' in body
    assert '"nav": 110.0' in body
    assert "Voir les données" in body  # alternative accessible


def test_the_period_limits_the_curve_but_not_the_positions(logged_client, portfolio, points):
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2025-11-03",
        nav=Decimal("9000"),
        cash=Decimal("9000"),
        benchmark="CAC",
        benchmark_close=Decimal("7000"),
    )

    everything = logged_client.get(reverse("dashboard")).context
    last_month = logged_client.get(reverse("dashboard"), {"period": "1M"}).context

    assert len(everything["curve"]) == 3
    assert [item["session"] for item in last_month["curve"]] == ["2026-01-05", "2026-01-06"]
    # Les positions restent celles de la dernière session, quelle que soit la période.
    assert [row["ticker"] for row in last_month["rows"]] == ["AAA", "BBB"]


def test_an_unknown_period_falls_back_to_everything(logged_client, portfolio, points):
    response = logged_client.get(reverse("dashboard"), {"period": "<script>"})

    assert response.status_code == 200
    assert response.context["period"] == "ALL"


# --- Positions ----------------------------------------------------------------


def test_the_positions_table_hides_flat_positions_and_flags_shorts(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    assert "AAA" in body and "BBB" in body
    assert "LONG" in body and "SHORT" in body
    assert "ZERO" not in body
    assert "Aucune position ouverte" not in body


def test_positions_are_sorted_on_the_server(logged_client, portfolio, points):
    by_weight = logged_client.get(reverse("dashboard")).context["rows"]
    ascending = logged_client.get(reverse("dashboard"), {"sort": "ticker", "dir": "asc"}).context
    descending = logged_client.get(reverse("dashboard"), {"sort": "ticker", "dir": "desc"}).context

    assert [row["ticker"] for row in by_weight] == ["AAA", "BBB"]
    assert [row["ticker"] for row in ascending["rows"]] == ["AAA", "BBB"]
    assert [row["ticker"] for row in descending["rows"]] == ["BBB", "AAA"]
    # Les en-têtes annoncent le tri courant et le sens du prochain clic.
    headers = {column["key"]: column for column in ascending["columns"]}
    assert headers["ticker"]["arrow"] == "▲"
    assert headers["ticker"]["next"] == "desc"
    assert headers["weight"]["arrow"] == ""


def test_an_unknown_sort_column_falls_back_to_weight(logged_client, portfolio, points):
    response = logged_client.get(reverse("dashboard"), {"sort": "1; DROP TABLE", "dir": "?"})

    assert response.status_code == 200
    assert response.context["sort"] == "weight"
    assert response.context["direction"] == "desc"


def test_sort_links_replace_the_positions_fragment_only(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard")).content.decode()

    assert 'hx-target="#positions"' in body
    query = "period=ALL&amp;sort=ticker&amp;dir=asc"  # `&amp;` : le HTML reste valide
    assert f'hx-get="{reverse("dashboard_positions")}?{query}"' in body
    # Le lien reste valable sans JavaScript : il renvoie la page complète.
    assert f'href="{reverse("dashboard")}?{query}"' in body


# --- Fragments HTMX -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "marker"),
    [
        ("dashboard_kpis", 'id="kpis"'),
        ("dashboard_equity", 'id="equity"'),
        ("dashboard_positions", 'id="positions"'),
    ],
)
def test_a_fragment_returns_only_its_block(logged_client, portfolio, points, name, marker):
    response = logged_client.get(reverse(name))
    body = response.content.decode()

    assert response.status_code == 200
    assert marker in body
    assert "<!DOCTYPE html>" not in body
    assert "Déconnexion" not in body


def test_the_kpi_fragment_polls_itself_every_30_seconds(logged_client, portfolio, points):
    body = logged_client.get(reverse("dashboard_kpis"), {"period": "3M"}).content.decode()

    assert f'hx-get="{reverse("dashboard_kpis")}?period=3M"' in body
    assert "hx-trigger=\"every 30s [document.visibilityState=='visible']\"" in body
    assert 'hx-swap="outerHTML"' in body


def test_the_positions_fragment_keeps_the_period_and_the_sort(logged_client, portfolio, points):
    response = logged_client.get(
        reverse("dashboard_positions"), {"period": "3M", "sort": "ticker", "dir": "asc"}
    )
    body = response.content.decode()

    assert [row["ticker"] for row in response.context["rows"]] == ["AAA", "BBB"]
    assert "period=3M&amp;sort=ticker&amp;dir=desc" in body


def test_the_equity_fragment_publishes_the_same_curve(logged_client, portfolio, points):
    response = logged_client.get(reverse("dashboard_equity"))
    body = response.content.decode()

    assert 'id="chart-equity"' in body
    assert len(response.context["curve"]) == 2
    assert "<polyline" in body


# --- États vides --------------------------------------------------------------


def test_a_client_without_a_portfolio_gets_a_clean_empty_state(client, client_user):
    client.force_login(client_user)

    response = client.get(reverse("dashboard"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Aucun portefeuille rattaché" in body
    assert 'id="kpis"' not in body
    assert response.context["portfolio"] is None


def test_a_portfolio_without_any_point_shows_the_empty_history_state(logged_client, portfolio):
    response = logged_client.get(reverse("dashboard"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Pas encore d'historique" in body
    assert "Momentum CAC 40" in body  # l'en-tête et la fraîcheur restent affichés
    assert response.context["has_points"] is False
    assert response.context["kpis"] == []


def test_a_single_point_shows_the_kpis_but_no_curve(logged_client, portfolio):
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2026-01-05",
        nav=Decimal("10000"),
        cash=Decimal("10000"),
        benchmark="CAC",
        benchmark_close=Decimal("7500"),
    )

    response = logged_client.get(reverse("dashboard"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Pas encore assez d'historique" in body
    assert "Valeur nette (NAV)" in body
    assert 'id="chart-equity"' not in body
    assert response.context["has_history"] is False


def test_an_empty_book_shows_the_positions_empty_state(logged_client, portfolio):
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2026-01-05",
        nav=Decimal("10000"),
        cash=Decimal("10000"),
        benchmark="CAC",
        benchmark_close=Decimal("7500"),
    )

    body = logged_client.get(reverse("dashboard")).content.decode()

    assert "Aucune position ouverte" in body


def test_a_history_without_nav_does_not_break_the_page(logged_client, portfolio):
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2026-01-05",
        nav=Decimal("0"),
        cash=Decimal("0"),
        benchmark="CAC",
        benchmark_close=Decimal("7500"),
        positions={"AAA": 10},
        marks={"AAA": 100},
    )

    response = logged_client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert response.context["rows"][0]["weight"] == 0.0


# --- Cloisonnement ------------------------------------------------------------


def test_a_client_never_sees_another_clients_portfolio(client):
    other = User.objects.create_user(email="autre@example.com", password="mot-de-passe-de-test-6")
    foreign = Portfolio.objects.create(name="autre-fonds", display_name="Autre Fonds", client=other)
    LedgerPoint.objects.create(
        portfolio=foreign,
        session="2026-01-05",
        nav=Decimal("5000"),
        cash=Decimal("5000"),
        benchmark="CAC",
        benchmark_close=Decimal("7500"),
        positions={"ZZZ": 10},
        marks={"ZZZ": 100},
    )
    client.force_login(other)

    body = client.get(reverse("dashboard")).content.decode()

    assert "Autre Fonds" in body
    assert "ZZZ" in body
    # Le portefeuille de l'autre client (fixture `portfolio`, « Momentum CAC 40 ») reste hors champ.
    assert "Momentum CAC 40" not in body
    assert "AAA" not in body
