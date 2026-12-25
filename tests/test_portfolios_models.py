"""Modèles de portefeuilles : `Portfolio`, `LedgerPoint`, `SyncRun`, `Job` (PRD §6.4)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from freezegun import freeze_time

from apps.core.currencies import CURRENCY_CHOICES, DEFAULT_CURRENCY
from apps.portfolios.models import Job, LedgerPoint, Mandate, Portfolio, SyncRun

pytestmark = pytest.mark.django_db


def make_point(portfolio: Portfolio, session: str = "2026-12-23", **extra) -> LedgerPoint:
    """Un point de ledger valide, tel que la sync l'écrira depuis l'API (PRD §6.3)."""
    fields = {
        "nav": Decimal("100250.5000"),
        "cash": Decimal("40250.5000"),
        "benchmark": "SPY",
        "benchmark_close": Decimal("612.3400"),
        "rebalance": True,
        "positions": {"AAPL": 12, "MSFT": 4},
        "marks": {"AAPL": 235.1, "MSFT": 512.4},
        "prev_hash": None,
        "hash": "a" * 64,
    }
    fields.update(extra)
    return LedgerPoint.objects.create(portfolio=portfolio, session=session, **fields)


@pytest.fixture
def portfolio(db) -> Portfolio:
    return Portfolio.objects.create(name="alpha", display_name="Fonds Alpha")


# --- Portfolio --------------------------------------------------------------


def test_a_new_portfolio_starts_usd_active_and_in_sync(portfolio):
    assert portfolio.base_currency == DEFAULT_CURRENCY == "USD"
    assert portfolio.is_active is True
    assert portfolio.auto_sync is True and portfolio.show_tournament is True
    assert portfolio.client is None and portfolio.last_synced_at is None
    assert str(portfolio) == "Fonds Alpha"


def test_without_a_display_name_the_portfolio_shows_its_fund_slug():
    assert str(Portfolio.objects.create(name="beta")) == "beta"


def test_the_currency_is_one_of_the_registry_choices(portfolio):
    assert tuple(Portfolio._meta.get_field("base_currency").choices) == CURRENCY_CHOICES
    portfolio.base_currency = "EUR"
    portfolio.full_clean()  # une devise du registre passe

    portfolio.base_currency = "GBP"
    with pytest.raises(ValidationError) as error:
        portfolio.full_clean()
    assert "base_currency" in error.value.message_dict


def test_the_fund_name_is_unique():
    Portfolio.objects.create(name="alpha")

    with pytest.raises(IntegrityError), transaction.atomic():
        Portfolio.objects.create(name="alpha")


def test_a_client_holds_at_most_one_portfolio(portfolio, client_user):
    portfolio.client = client_user
    portfolio.save(update_fields=["client"])

    assert client_user.portfolio == portfolio
    with pytest.raises(IntegrityError), transaction.atomic():
        Portfolio.objects.create(name="beta", client=client_user)


def test_a_client_without_portfolio_is_a_missing_related_object(client_user):
    with pytest.raises(Portfolio.DoesNotExist):
        _ = client_user.portfolio


def test_deleting_a_client_leaves_the_portfolio_unassigned(portfolio, client_user):
    portfolio.client = client_user
    portfolio.save(update_fields=["client"])

    client_user.delete()

    portfolio.refresh_from_db()
    assert portfolio.client is None


def test_portfolios_are_listed_by_fund_name():
    for name in ("charlie", "alpha", "bravo"):
        Portfolio.objects.create(name=name)

    assert [item.name for item in Portfolio.objects.all()] == ["alpha", "bravo", "charlie"]


# --- LedgerPoint ------------------------------------------------------------


def test_a_point_keeps_the_book_the_mark_and_the_chain(portfolio):
    point = make_point(portfolio)

    assert point.nav == Decimal("100250.5000") and point.cash == Decimal("40250.5000")
    assert point.benchmark == "SPY" and point.benchmark_close == Decimal("612.3400")
    assert point.rebalance is True
    assert point.positions == {"AAPL": 12, "MSFT": 4} and point.marks == {"AAPL": 235.1, "MSFT": 512.4}
    assert point.prev_hash is None and len(point.hash) == 64
    assert point.ingested_at is not None


def test_one_point_per_session_and_portfolio(portfolio):
    make_point(portfolio, session="2026-12-23")

    with pytest.raises(IntegrityError), transaction.atomic():
        make_point(portfolio, session="2026-12-23")


def test_two_portfolios_may_share_a_session(portfolio):
    other = Portfolio.objects.create(name="beta")

    make_point(portfolio, session="2026-12-23")
    make_point(other, session="2026-12-23")

    assert LedgerPoint.objects.filter(session="2026-12-23").count() == 2


def test_points_read_oldest_first_whatever_the_insertion_order(portfolio):
    for session in ("2026-12-24", "2026-12-22", "2026-12-23"):
        make_point(portfolio, session=session)

    assert [point.session for point in portfolio.points.all()] == [
        "2026-12-22",
        "2026-12-23",
        "2026-12-24",
    ]


def test_a_portfolio_with_points_cannot_be_deleted(portfolio):
    make_point(portfolio)

    with pytest.raises(ProtectedError):
        portfolio.delete()


def test_a_portfolio_without_points_can_be_deleted():
    empty = Portfolio.objects.create(name="empty")

    empty.delete()

    assert Portfolio.objects.count() == 0


# --- SyncRun ----------------------------------------------------------------


def test_a_sync_run_defaults_to_ok_with_no_points(portfolio):
    run = SyncRun.objects.create(portfolio=portfolio)

    assert run.status == SyncRun.Status.OK == "ok"
    assert run.points_added == 0 and run.error == ""
    assert run.started_at is not None and run.finished_at is None
    assert set(SyncRun.Status.values) == {"ok", "partial", "error"}


def test_a_sync_run_keeps_what_went_wrong(portfolio):
    run = SyncRun.objects.create(portfolio=portfolio, status="error", error="API indisponible")

    assert run.error == "API indisponible"
    assert run.get_status_display() == "Erreur"


def test_sync_runs_are_listed_newest_first(portfolio):
    with freeze_time("2026-12-23 09:00:00"):
        old = SyncRun.objects.create(portfolio=portfolio)
    with freeze_time("2026-12-24 09:00:00"):
        new = SyncRun.objects.create(portfolio=portfolio)

    assert list(portfolio.sync_runs.all()) == [new, old]


def test_deleting_a_portfolio_takes_its_sync_runs_along(portfolio):
    SyncRun.objects.create(portfolio=portfolio)

    portfolio.delete()

    assert SyncRun.objects.count() == 0


# --- Job --------------------------------------------------------------------


def test_a_job_is_queued_until_the_worker_picks_it_up(portfolio, admin_user):
    job = Job.objects.create(kind=Job.Kind.TICK, portfolio=portfolio, requested_by=admin_user)

    assert job.status == Job.Status.QUEUED == "queued"
    assert job.result == {} and job.message == "" and job.rq_job_id == ""
    assert job.started_at is None and job.finished_at is None and job.created_at is not None
    assert job.get_kind_display() in str(job) and job.get_status_display() in str(job)


def test_the_job_kinds_are_the_admin_actions(portfolio):
    """Une espèce par action du back-office (PRD §5.1.3) + la vérification du ledger."""
    assert set(Job.Kind.values) == {"sync", "tick", "halt", "resume", "deploy", "verify"}
    assert set(Job.Status.values) == {"queued", "running", "ok", "error"}


def test_a_job_needs_no_portfolio_nor_requester():
    """`deploy` crée le fonds, `verify` balaie tous les portefeuilles : pas de cible unique."""
    job = Job.objects.create(kind=Job.Kind.DEPLOY)

    assert job.portfolio is None and job.requested_by is None


def test_a_job_survives_the_portfolio_and_the_admin_that_are_gone(portfolio, admin_user):
    job = Job.objects.create(kind=Job.Kind.SYNC, portfolio=portfolio, requested_by=admin_user)

    admin_user.delete()
    portfolio.delete()  # aucun point : la suppression passe

    job.refresh_from_db()
    assert job.portfolio is None and job.requested_by is None
    assert job.status == Job.Status.QUEUED


def test_jobs_are_listed_newest_first(portfolio):
    with freeze_time("2026-12-23 09:00:00"):
        old = Job.objects.create(kind=Job.Kind.SYNC, portfolio=portfolio)
    with freeze_time("2026-12-24 09:00:00"):
        new = Job.objects.create(kind=Job.Kind.SYNC, portfolio=portfolio)

    assert list(Job.objects.all()) == [new, old]


# --- Mandate ----------------------------------------------------------------


def test_a_mandate_is_valid_until_the_api_says_it_cannot_load():
    """`error` vide = déployable ; le moindre refus de l'API le sort du select du formulaire."""
    good = Mandate.objects.create(name="momentum", path="/mandates/momentum.yaml", spec={"name": "momentum"})
    broken = Mandate.objects.create(name="casse", spec=None, error="strategies: field required")

    assert good.is_valid is True and broken.is_valid is False
    assert str(good) == "momentum"


def test_the_mandate_preview_is_the_indented_definition():
    """L'aperçu repliable du formulaire : le JSON indenté, lisible tel quel (sans accents échappés)."""
    mandate = Mandate.objects.create(name="momentum", spec={"name": "momentum", "title": "Élan"})

    assert mandate.spec_preview == '{\n  "name": "momentum",\n  "title": "Élan"\n}'
    assert Mandate.objects.create(name="vide").spec_preview == ""


def test_mandates_are_listed_by_name_and_one_name_is_one_row():
    Mandate.objects.create(name="value")
    Mandate.objects.create(name="momentum")

    assert list(Mandate.objects.values_list("name", flat=True)) == ["momentum", "value"]
    with pytest.raises(IntegrityError):
        Mandate.objects.create(name="momentum")
