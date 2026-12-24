"""Calculs du tableau de bord (PRD §6.7) : fonctions pures, sans base ni requête.

Les points sont des `LedgerPoint` **non enregistrés** : `metrics` ne lit que leurs
attributs, donc ces tests tournent sans transaction ni fixture `db`.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.portfolios import metrics, svg
from apps.portfolios.models import LedgerPoint


def point(session, nav, *, cash="0", close="100", positions=None, marks=None, benchmark="SPY"):
    """Un point de ledger en mémoire, dans la devise du fonds."""
    return LedgerPoint(
        session=session,
        nav=Decimal(str(nav)),
        cash=Decimal(str(cash)),
        benchmark=benchmark,
        benchmark_close=Decimal(str(close)),
        positions=positions or {},
        marks=marks or {},
    )


class TestPeriods:
    @pytest.mark.parametrize(
        ("given", "expected"), [("1m", "1M"), ("3M", "3M"), ("ytd", "YTD"), ("ALL", "ALL")]
    )
    def test_a_known_period_is_normalized(self, given, expected):
        assert metrics.normalize_period(given) == expected

    @pytest.mark.parametrize("given", [None, "", "bidon", "2Y", "<script>"])
    def test_an_unknown_period_falls_back_to_all(self, given):
        assert metrics.normalize_period(given) == metrics.DEFAULT_PERIOD

    @pytest.mark.parametrize(
        ("session", "expected"),
        [("2026-01-05", "2026-01-05"), ("2026-01-05T14:30:00", "2026-01-05")],
    )
    def test_a_session_is_read_as_a_date(self, session, expected):
        assert metrics.parse_session(session).isoformat() == expected

    def test_all_keeps_every_point(self):
        points = [point("2025-01-02", 100), point("2026-01-05", 110)]

        assert metrics.slice_period(points, "ALL") == points

    def test_one_month_is_counted_back_from_the_last_session(self):
        points = [point("2025-11-20", 100), point("2025-12-10", 101), point("2026-01-05", 102)]

        kept = metrics.slice_period(points, "1M")

        assert [item.session for item in kept] == ["2025-12-10", "2026-01-05"]

    def test_ytd_starts_on_the_first_of_january(self):
        points = [point("2025-12-31", 100), point("2026-01-02", 101)]

        assert [item.session for item in metrics.slice_period(points, "YTD")] == ["2026-01-02"]

    def test_an_empty_history_slices_to_nothing(self):
        assert metrics.slice_period([], "1M") == []


class TestPerformance:
    def test_returns_series_starts_with_none(self):
        points = [point("2026-01-05", 100), point("2026-01-06", 110), point("2026-01-07", 99)]

        assert metrics.returns_series(points) == [None, pytest.approx(0.10), pytest.approx(-0.10)]

    def test_total_return_needs_two_points(self):
        assert metrics.total_return([point("2026-01-05", 100)]) is None
        assert metrics.total_return([]) is None

    def test_total_return_is_measured_from_the_first_point(self):
        points = [point("2026-01-05", 10_000), point("2026-01-06", 11_000)]

        assert metrics.total_return(points) == pytest.approx(0.10)

    def test_total_return_survives_a_zero_origin(self):
        points = [point("2026-01-05", 0), point("2026-01-06", 100)]

        assert metrics.total_return(points) is None

    def test_benchmark_return_follows_the_index(self):
        points = [point("2026-01-05", 100, close=5000), point("2026-01-06", 100, close=5100)]

        assert metrics.benchmark_return(points) == pytest.approx(0.02)

    def test_session_change_gives_amount_and_fraction(self):
        points = [point("2026-01-05", 1000), point("2026-01-06", 1100)]

        amount, fraction = metrics.session_change(points)

        assert amount == Decimal("100.0")
        assert fraction == pytest.approx(0.10)

    def test_session_change_is_none_before_two_points(self):
        assert metrics.session_change([point("2026-01-05", 1000)]) is None

    def test_normalize_puts_the_first_point_at_base(self):
        assert metrics.normalize([200, 220, 180]) == [
            pytest.approx(100.0),
            pytest.approx(110.0),
            pytest.approx(90.0),
        ]

    def test_normalize_accepts_another_base_and_json_strings(self):
        assert metrics.normalize([50, "75"], base=1) == [pytest.approx(1.0), pytest.approx(1.5)]

    def test_normalize_handles_zero_and_empty_series(self):
        assert metrics.normalize([]) == []
        assert metrics.normalize([0, 5]) == [100.0, 100.0]

    def test_equity_series_normalizes_nav_and_benchmark_together(self):
        points = [
            point("2026-01-05", 1000, close=4000),
            point("2026-01-06", 1100, close=4200),
        ]

        series = metrics.equity_series(points)

        assert series[0] == {
            "session": "2026-01-05",
            "date": "2026-01-05",
            "nav": pytest.approx(100.0),
            "benchmark": pytest.approx(100.0),
        }
        assert series[1]["nav"] == pytest.approx(110.0)
        assert series[1]["benchmark"] == pytest.approx(105.0)


class TestDrawdown:
    def test_drawdown_is_measured_from_the_running_peak(self):
        points = [point("2026-01-05", 100), point("2026-01-06", 120), point("2026-01-07", 90)]

        series = metrics.drawdown_series(points)

        assert series == [pytest.approx(0.0), pytest.approx(0.0), pytest.approx(-0.25)]

    def test_current_drawdown_is_the_last_point(self):
        points = [point("2026-01-05", 100), point("2026-01-06", 80)]

        assert metrics.current_drawdown(points) == pytest.approx(-0.20)

    def test_max_drawdown_is_the_worst_point(self):
        points = [point("2026-01-05", 100), point("2026-01-06", 70), point("2026-01-07", 90)]

        assert metrics.max_drawdown(points) == pytest.approx(-0.30)

    def test_drawdown_of_an_empty_history_is_none(self):
        assert metrics.current_drawdown([]) is None
        assert metrics.max_drawdown([]) is None


class TestExposure:
    @pytest.fixture
    def book(self):
        return point(
            "2026-01-06",
            1000,
            cash=400,
            positions={"AAA": 5, "BBB": -2, "ZERO": 0},
            marks={"AAA": 100, "BBB": 50, "ZERO": 10},
        )

    def test_weights_are_signed_and_skip_flat_positions(self, book):
        assert metrics.weights(book) == {
            "AAA": pytest.approx(0.5),
            "BBB": pytest.approx(-0.1),
        }

    def test_weights_are_empty_without_nav(self):
        empty = point("2026-01-06", 0, positions={"AAA": 5}, marks={"AAA": 100})

        assert metrics.weights(empty) == {}

    def test_cash_weight_is_the_share_left_in_cash(self, book):
        assert metrics.cash_weight(book) == pytest.approx(0.4)

    def test_gross_exposure_adds_both_sides(self, book):
        assert metrics.gross_exposure(book) == pytest.approx(0.6)

    def test_net_exposure_is_directional(self, book):
        assert metrics.net_exposure(book) == pytest.approx(0.4)

    def test_exposures_are_none_without_nav(self):
        empty = point("2026-01-06", 0)

        assert metrics.gross_exposure(empty) is None
        assert metrics.net_exposure(empty) is None


class TestPositions:
    @pytest.fixture
    def points(self):
        return [
            point(
                "2026-01-05",
                1000,
                positions={"AAA": 5, "BBB": -2},
                marks={"AAA": 100, "BBB": 50},
            ),
            point(
                "2026-01-06",
                1000,
                positions={"AAA": 4, "BBB": -2, "GONE": 0},
                marks={"AAA": 110, "BBB": 40, "GONE": 10},
            ),
        ]

    def test_one_row_per_open_position_only(self, points):
        rows = metrics.position_rows(points)

        assert [row["ticker"] for row in rows] == ["AAA", "BBB"]

    def test_a_row_carries_parts_mark_value_and_weight(self, points):
        row = metrics.position_rows(points)[0]

        assert row["side"] == "long"
        assert row["shares"] == Decimal("4")
        assert row["mark"] == Decimal("110")
        assert row["value"] == Decimal("440")
        assert row["weight"] == pytest.approx(0.44)

    def test_a_short_position_is_flagged_and_compared_to_yesterday(self, points):
        row = metrics.position_rows(points)[1]

        assert row["side"] == "short"
        assert row["change"] == pytest.approx(-0.20)
        assert row["contribution"] == pytest.approx(row["weight"] * row["change"])

    def test_the_bar_is_scaled_on_the_biggest_weight(self, points):
        rows = metrics.position_rows(points)

        assert rows[0]["bar"] == pytest.approx(100.0)
        assert rows[1]["bar"] < 100.0

    def test_a_single_point_has_no_change(self):
        lonely = point("2026-01-05", 1000, positions={"AAA": 1}, marks={"AAA": 100})

        assert metrics.position_rows([lonely])[0]["change"] is None
        assert metrics.position_rows([lonely])[0]["contribution"] is None

    def test_an_empty_history_has_no_rows(self):
        assert metrics.position_rows([]) == []


class TestSorting:
    @pytest.fixture
    def rows(self):
        return [
            {"ticker": "BBB", "weight": 0.2, "change": None},
            {"ticker": "AAA", "weight": 0.5, "change": -0.03},
            {"ticker": "CCC", "weight": -0.1, "change": 0.04},
        ]

    def test_weights_sort_descending_by_default(self, rows):
        assert [row["ticker"] for row in metrics.sort_rows(rows)] == ["AAA", "BBB", "CCC"]

    def test_an_unknown_column_falls_back_to_weight(self, rows):
        assert metrics.normalize_sort("n_importe_quoi") == metrics.DEFAULT_SORT
        assert metrics.normalize_sort("TICKER") == "ticker"

    def test_tickers_sort_ascending_and_ignore_case(self, rows):
        rows[0]["ticker"] = "aaa"

        ordered = metrics.sort_rows(rows, "ticker", "asc")

        assert [row["ticker"] for row in ordered] == ["aaa", "AAA", "CCC"]

    def test_missing_values_are_pushed_to_the_end(self, rows):
        ordered = metrics.sort_rows(rows, "change", "desc")

        assert [row["ticker"] for row in ordered] == ["CCC", "AAA", "BBB"]

    @pytest.mark.parametrize(
        ("given", "key", "expected"),
        [
            (None, "weight", "desc"),
            ("asc", "weight", "asc"),
            ("DESC", "ticker", "desc"),
            ("bizarre", "ticker", "asc"),
            ("bizarre", "value", "desc"),
        ],
    )
    def test_direction_defaults_depend_on_the_column(self, given, key, expected):
        assert metrics.sort_direction(given, key=key) == expected


class TestSvg:
    def test_a_line_starts_left_and_ends_right(self):
        points = svg.line_points([100, 110, 105], width=600, height=160, padding=2)

        coordinates = [tuple(map(float, item.split(","))) for item in points.split()]

        assert len(coordinates) == 3
        assert coordinates[0][0] == pytest.approx(2.0)
        assert coordinates[-1][0] == pytest.approx(598.0)
        # Le plus haut de la série touche le bord haut, le plus bas le bord bas.
        assert coordinates[1][1] == pytest.approx(2.0)
        assert coordinates[0][1] == pytest.approx(158.0)

    def test_a_flat_series_runs_through_the_middle(self):
        points = svg.line_points([5, 5, 5], width=600, height=160)

        assert all(float(item.split(",")[1]) == pytest.approx(80.0) for item in points.split())

    def test_fewer_than_two_points_draw_nothing(self):
        assert svg.line_points([1]) == ""
        assert svg.area_points([]) == ""

    def test_an_area_closes_on_the_baseline(self):
        points = svg.area_points([100, 110], width=600, height=160, padding=2).split()

        assert len(points) == 4
        assert points[2] == "598.0,160.0"
        assert points[3] == "2.0,160.0"

    def test_shared_bounds_keep_two_series_comparable(self):
        nav = svg.line_points([100, 110], width=600, height=200, bounds=(90, 110)).split()
        benchmark = svg.line_points([100, 100], width=600, height=200, bounds=(90, 110)).split()

        # Même valeur → même ordonnée dans les deux séries ; le haut des bornes au bord.
        assert float(nav[0].split(",")[1]) == float(benchmark[0].split(",")[1]) == pytest.approx(100.0)
        assert float(nav[1].split(",")[1]) == pytest.approx(2.0)
