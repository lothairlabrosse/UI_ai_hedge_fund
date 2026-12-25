"""Synchronisation des portefeuilles (PRD §6.5) : ledger incrémental, idempotence, issues.

L'API est simulée avec `respx` : les deux routes lues par la sync
(`/api/paper/funds/{name}` et `…/ledger?since=`) répondent les schémas du moteur.
La base, elle, est réelle : `LedgerPoint`, `SyncRun` et `Portfolio.last_synced_at`.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from io import StringIO

import httpx
import pytest
import respx
from django.core.management import CommandError, call_command

from apps.portfolios import api_client, sync
from apps.portfolios.api_client import HedgeFundClient
from apps.portfolios.models import LedgerPoint, Mandate, Portfolio, SyncRun

pytestmark = pytest.mark.django_db

BASE = "http://api.test"
TOKEN = "jeton-de-test-001"
NAME = "momentum-cac40"


def fund_payload(*, sessions: int, name: str = NAME) -> dict:
    """`GET /api/paper/funds/{name}` : la fiche du fonds et ses compteurs."""
    return {
        "name": name,
        "mandate": "momentum",
        "universe": ["AI.PA", "MC.PA"],
        "cadence": "weekly",
        "capital": 100000.0,
        "created": "2026-01-05T09:00:00",
        "sessions": sessions,
        "last_session": None,
        "nav": None,
        "halted": None,
        "running": False,
        "deployed": {},
        "latest": None,
        "pending": None,
    }


def chain(sessions: list[str], *, name: str = NAME, broken_at: str | None = None) -> dict:
    """Le ledger du fonds : une chaîne d'empreintes, rompue à `broken_at` si demandé."""
    points = []
    previous = None
    for index, session in enumerate(sessions):
        digest = hashlib.sha256(f"{name}:{session}".encode()).hexdigest()
        points.append(
            {
                "session": session,
                "nav": 100000.0 + index * 1250.0,
                "cash": 40000.0,
                "benchmark": "CAC40",
                "benchmark_close": 7500.0 + index,
                "rebalance": index == 0,
                "positions": {"AI.PA": 10},
                "marks": {"AI.PA": 150.0},
                "prev_hash": "0" * 64 if session == broken_at else previous,
                "hash": digest,
            }
        )
        previous = digest
    return {"name": name, "count": len(points), "points": points}


def mock_market(
    sessions: list[str], *, fund_sessions: int | None = None, broken_at: str | None = None, name: str = NAME
) -> None:
    """Branche les deux routes de l'API sur le même ledger."""
    respx.get(f"{BASE}/api/paper/funds/{name}").respond(
        200, json=fund_payload(sessions=len(sessions) if fund_sessions is None else fund_sessions, name=name)
    )
    respx.get(f"{BASE}/api/paper/funds/{name}/ledger").respond(
        200, json=chain(sessions, name=name, broken_at=broken_at)
    )


@pytest.fixture
def api_settings(settings):
    """Les réglages de l'API, sans dormir pour de vrai entre deux essais."""
    settings.HEDGE_FUND_API_URL = BASE
    settings.HEDGE_FUND_API_TOKEN = TOKEN
    settings.HEDGE_FUND_API_TIMEOUT = 1
    return settings


@pytest.fixture
def api(api_settings, monkeypatch):
    monkeypatch.setattr(api_client.time, "sleep", lambda _seconds: None)
    with HedgeFundClient() as client:
        yield client


@pytest.fixture
def portfolio(db) -> Portfolio:
    return Portfolio.objects.create(name=NAME, display_name="Momentum CAC 40", base_currency="EUR")


# --- Le ledger --------------------------------------------------------------


@respx.mock
def test_sync_writes_the_ledger_and_stamps_the_freshness(portfolio, api):
    mock_market(["2026-01-05", "2026-01-12"])

    run = sync.sync_portfolio(portfolio, api=api)

    assert run.portfolio == portfolio
    assert run.status == SyncRun.Status.OK and run.error == ""
    assert run.points_added == 2 and run.finished_at is not None
    rows = list(portfolio.points.order_by("session"))
    assert [row.session for row in rows] == ["2026-01-05", "2026-01-12"]
    first = rows[0]
    assert first.nav == Decimal("100000.0000") and first.cash == Decimal("40000.0000")
    assert first.benchmark == "CAC40" and first.benchmark_close == Decimal("7500.0000")
    assert first.rebalance is True
    assert first.positions == {"AI.PA": 10} and first.marks == {"AI.PA": 150.0}
    assert first.prev_hash is None
    assert first.hash == hashlib.sha256(f"{NAME}:2026-01-05".encode()).hexdigest()
    assert rows[1].prev_hash == first.hash
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is not None


@respx.mock
def test_a_second_sync_adds_nothing(portfolio, api):
    mock_market(["2026-01-05", "2026-01-12"])
    sync.sync_portfolio(portfolio, api=api)

    again = sync.sync_portfolio(portfolio, api=api)

    assert again.status == SyncRun.Status.OK and again.points_added == 0
    assert LedgerPoint.objects.filter(portfolio=portfolio).count() == 2
    assert SyncRun.objects.filter(portfolio=portfolio).count() == 2


@respx.mock
def test_the_next_sync_asks_only_from_the_last_known_session(portfolio, api):
    respx.get(f"{BASE}/api/paper/funds/{NAME}").mock(
        side_effect=[
            httpx.Response(200, json=fund_payload(sessions=2)),
            httpx.Response(200, json=fund_payload(sessions=3)),
        ]
    )
    ledger = respx.get(f"{BASE}/api/paper/funds/{NAME}/ledger").mock(
        side_effect=[
            httpx.Response(200, json=chain(["2026-01-05", "2026-01-12"])),
            httpx.Response(200, json=chain(["2026-01-12", "2026-01-19"])),
        ]
    )

    first = sync.sync_portfolio(portfolio, api=api)
    second = sync.sync_portfolio(portfolio, api=api)

    assert ledger.calls[0].request.url.params.get("since") is None
    assert ledger.calls[1].request.url.params["since"] == "2026-01-12"
    assert first.points_added == 2 and second.points_added == 1
    assert second.status == SyncRun.Status.OK  # le point déjà connu n'est pas un doublon
    assert list(portfolio.points.order_by("session").values_list("session", flat=True)) == [
        "2026-01-05",
        "2026-01-12",
        "2026-01-19",
    ]


# --- Intégrité --------------------------------------------------------------


@respx.mock
def test_a_broken_chain_is_stored_but_flagged(portfolio, api):
    mock_market(["2026-01-05", "2026-01-12"], broken_at="2026-01-12")

    run = sync.sync_portfolio(portfolio, api=api, verify_chain=True)

    assert run.status == SyncRun.Status.PARTIAL and run.points_added == 2
    assert "rompue" in run.error and "2026-01-12" in run.error
    assert portfolio.points.count() == 2
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is not None


@respx.mock
def test_without_verify_a_broken_chain_passes_unnoticed(portfolio, api):
    mock_market(["2026-01-05", "2026-01-12"], broken_at="2026-01-12")

    run = sync.sync_portfolio(portfolio, api=api)

    assert run.status == SyncRun.Status.OK and run.error == ""


@respx.mock
def test_the_chain_is_checked_against_the_stored_tail(portfolio, api):
    respx.get(f"{BASE}/api/paper/funds/{NAME}").mock(
        side_effect=[
            httpx.Response(200, json=fund_payload(sessions=2)),
            httpx.Response(200, json=fund_payload(sessions=3)),
        ]
    )
    first = chain(["2026-01-05", "2026-01-12"])
    stored_hash = first["points"][-1]["hash"]
    orphan = {**first["points"][-1], "session": "2026-01-19", "prev_hash": "f" * 64, "hash": "e" * 64}
    respx.get(f"{BASE}/api/paper/funds/{NAME}/ledger").mock(
        side_effect=[
            httpx.Response(200, json=first),
            httpx.Response(200, json={"name": NAME, "count": 1, "points": [orphan]}),
        ]
    )
    sync.sync_portfolio(portfolio, api=api)  # la chaîne connue, sans vérification

    run = sync.sync_portfolio(portfolio, api=api, verify_chain=True)

    assert run.status == SyncRun.Status.PARTIAL and run.points_added == 1
    assert "2026-01-19" in run.error and stored_hash in run.error


@respx.mock
def test_a_ledger_shorter_than_the_api_claims_is_partial(portfolio, api):
    mock_market(["2026-01-05", "2026-01-12"], fund_sessions=5)

    run = sync.sync_portfolio(portfolio, api=api)

    assert run.status == SyncRun.Status.PARTIAL and run.points_added == 2
    assert "5 session(s)" in run.error and "le ledger en a 2" in run.error


# --- API muette ou refusante ------------------------------------------------


@respx.mock
def test_an_unreachable_api_is_a_failed_run_not_an_exception(portfolio, api):
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(503, json={"detail": "indisponible"})

    run = sync.sync_portfolio(portfolio, api=api)

    assert run.status == SyncRun.Status.ERROR and run.points_added == 0
    assert "indisponible" in run.error and run.finished_at is not None
    portfolio.refresh_from_db()
    assert portfolio.last_synced_at is None
    assert portfolio.points.count() == 0


@respx.mock
def test_an_unknown_fund_is_an_error_run(portfolio, api):
    respx.get(f"{BASE}/api/paper/funds/{NAME}").respond(404, json={"detail": f"no paper fund named {NAME!r}"})

    run = sync.sync_portfolio(portfolio, api=api)

    assert run.status == SyncRun.Status.ERROR
    assert "no paper fund named" in run.error


def test_last_session_is_the_cursor_and_the_pending_list_is_active_auto_sync(portfolio):
    assert sync.last_session(portfolio) is None
    LedgerPoint.objects.create(
        portfolio=portfolio,
        session="2026-01-12",
        nav=1,
        cash=1,
        benchmark="CAC40",
        benchmark_close=1,
        hash="a",
    )
    assert sync.last_session(portfolio) == "2026-01-12"

    Portfolio.objects.create(name="manuel", auto_sync=False)
    Portfolio.objects.create(name="paused", is_active=False)
    assert [item.name for item in sync.pending_portfolios()] == [NAME]


# --- La commande `sync_portfolios` (PRD §6.5) -------------------------------


@respx.mock
def test_the_command_syncs_and_prints_one_line_per_portfolio(api_settings):
    portfolio = Portfolio.objects.create(name=NAME)
    mock_market(["2026-01-05", "2026-01-12"])
    out = StringIO()

    call_command("sync_portfolios", stdout=out)

    assert f"ok       {NAME} : 2 point(s) ajouté(s)" in out.getvalue()
    assert SyncRun.objects.filter(portfolio=portfolio, status="ok").count() == 1


@respx.mock
def test_the_command_leaves_paused_and_manual_portfolios_alone(api_settings):
    Portfolio.objects.create(name="manuel", auto_sync=False)
    Portfolio.objects.create(name="paused", is_active=False)
    Portfolio.objects.create(name="gamma")
    mock_market([], name="gamma")

    call_command("sync_portfolios", stdout=StringIO())

    assert list(SyncRun.objects.values_list("portfolio__name", flat=True)) == ["gamma"]


@respx.mock
def test_the_command_can_be_given_a_portfolio_by_name(api_settings):
    Portfolio.objects.create(name="alpha", auto_sync=False)  # hors lot planifié, mais nommé
    mock_market([], name="alpha")

    call_command("sync_portfolios", "--portfolio", "alpha", stdout=StringIO())

    assert SyncRun.objects.filter(portfolio__name="alpha", status="ok").count() == 1


@respx.mock
def test_the_command_passes_verify_through(api_settings):
    Portfolio.objects.create(name="gamma")
    mock_market(["2026-01-05", "2026-01-12"], broken_at="2026-01-12", name="gamma")
    out = StringIO()

    call_command("sync_portfolios", "--verify", stdout=out)

    assert "partiel  gamma" in out.getvalue()
    assert SyncRun.objects.get().status == "partial"


@respx.mock
def test_the_command_exits_non_zero_when_a_portfolio_errored(api_settings):
    Portfolio.objects.create(name="gamma")
    respx.get(f"{BASE}/api/paper/funds/gamma").respond(503, json={"detail": "indisponible"})
    out = StringIO()

    with pytest.raises(CommandError, match="gamma"):
        call_command("sync_portfolios", stdout=out)

    assert "erreur   gamma : indisponible" in out.getvalue()
    assert SyncRun.objects.get().status == "error"


def test_an_unknown_portfolio_name_is_refused_before_any_call(api_settings):
    with pytest.raises(CommandError, match="inconnu"):
        call_command("sync_portfolios", "--portfolio", "ghost", stdout=StringIO())


def test_without_any_portfolio_the_command_says_so(api_settings):
    out = StringIO()

    call_command("sync_portfolios", stdout=out)

    assert "Aucun portefeuille à synchroniser." in out.getvalue()
    assert SyncRun.objects.count() == 0


def test_a_missing_token_stops_the_command_before_any_call(settings):
    settings.HEDGE_FUND_API_TOKEN = ""
    Portfolio.objects.create(name="gamma")

    with pytest.raises(CommandError, match="HEDGE_FUND_API_TOKEN"):
        call_command("sync_portfolios", stdout=StringIO())

    assert SyncRun.objects.count() == 0


# --- Les mandates : le snapshot que lit le formulaire de déploiement ---------


@respx.mock
def test_refresh_mandates_copies_the_list_and_prunes_the_vanished_ones(api):
    """La liste de l'API remplace celle d'avant : un mandate supprimé côté API disparaît d'ici."""
    Mandate.objects.create(name="parti", path="/mandates/parti.yaml")
    Mandate.objects.create(name="momentum", path="/mandates/momentum.yaml", error="ancienne erreur")
    respx.get(f"{BASE}/api/paper/mandates").respond(
        200,
        json={
            "root": "/mandates",
            "mandates": [
                {
                    "name": "momentum",
                    "path": "/mandates/momentum.yaml",
                    "spec": {"name": "momentum"},
                    "error": None,
                },
                {
                    "name": "casse",
                    "path": "/mandates/casse.yaml",
                    "spec": None,
                    "error": "strategies: required",
                },
            ],
        },
    )

    valid = sync.refresh_mandates(api=api)

    assert valid == 1  # seul `momentum` se déploie
    assert list(Mandate.objects.values_list("name", "error")) == [
        ("casse", "strategies: required"),
        ("momentum", ""),
    ]
    assert Mandate.objects.get(name="momentum").spec == {"name": "momentum"}
