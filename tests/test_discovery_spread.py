from __future__ import annotations

from datetime import date

from app.clustering import cell_key
from app.config import AlertRules, Discovery, Spread
from app.discovery import spread_metrics, window_bounds
from app.state import ObservationRecord

TODAY = date(2026, 11, 16)
SP = Spread()
AR = AlertRules()


def rec(oid, lat, lng, on="2026-11-10", user=1, q="needs_id", taxon=1):
    return ObservationRecord(
        observation_id=oid, taxon_id=taxon, observed_species="x", place_guess="",
        latitude=lat, longitude=lng, observed_on=on, created_at=on + "T00:00:00Z",
        window_ts=on, user_id=user, quality_grade=q,
    )


def bounds():
    return window_bounds(TODAY, Discovery())


def test_window_bounds():
    b = bounds()
    assert b.current_start == date(2026, 11, 2)
    assert b.prior_start == date(2026, 10, 19)
    assert b.lookback_start == date(2026, 9, 21)


def test_new_cells_unseeded_in_window_only():
    pts = {"A": (40.0, -83.0), "B": (41.0, -82.0), "C": (39.0, -84.0)}
    keys = {k: cell_key(*v, SP.cell_km) for k, v in pts.items()}
    hist = {
        keys["A"]: {"first_seen": "2026-11-10", "seeded": False},
        keys["B"]: {"first_seen": "2026-11-10", "seeded": True},
        keys["C"]: {"first_seen": "2026-10-01", "seeded": False},
    }
    recs = [rec(i, *v, user=i) for i, v in enumerate(pts.values(), 1)]
    m = spread_metrics(recs, hist, bounds(), 1.0, SP, AR)
    assert m.new_cells == {keys["A"]}
    assert len(m.cells_current) == 3


def test_score_formula():
    recs = [rec(i, 40.0 + i, -83.0, user=i) for i in range(1, 7)]
    recs += [rec(10 + i, 40.0, -83.0, on="2026-10-25", user=100 + i) for i in range(2)]
    cells = [cell_key(40.0 + i, -83.0, SP.cell_km) for i in (1, 2)]
    hist = {c: {"first_seen": "2026-11-10", "seeded": False} for c in cells}
    m = spread_metrics(recs, hist, bounds(), 1.5, SP, AR)
    assert len(m.new_cells) == 2
    assert (m.observers_current, m.observers_prior) == (6, 2)
    assert m.observer_growth == 2.0
    assert not m.has_cluster
    assert m.spread_score == 4.0


def test_effort_normalization_suppresses_growth():
    recs = [rec(i, None, None, user=i) for i in range(1, 5)]
    recs += [rec(10 + i, None, None, on="2026-10-25", user=100 + i) for i in range(2)]
    m = spread_metrics(recs, {}, bounds(), 2.0, SP, AR)
    assert m.observer_growth == 1.0
    assert m.spread_score == 0.0
    assert not m.shows_spread


def test_cluster_detected():
    recs = [rec(i, 40.0 + i * 0.002, -83.0, user=1) for i in range(1, 4)]
    m = spread_metrics(recs, {}, bounds(), 1.0, SP, AR)
    assert m.has_cluster
    assert m.spread_score == 1.0


def test_records_without_coords_are_ignored():
    recs = [rec(1, None, None), rec(2, 40.0, -83.0)]
    m = spread_metrics(recs, {}, bounds(), 1.0, SP, AR)
    assert len(m.cells_current) == 1
    assert not m.has_cluster
    assert m.recent_count == 2


def test_confirmed_counts_and_center():
    recs = [
        rec(1, 40.0, -83.0, q="research"),
        rec(2, 42.0, -81.0, q="needs_id"),
        rec(3, None, None, q="casual"),
        rec(4, 10.0, 10.0, on="2026-10-01"),
    ]
    m = spread_metrics(recs, {}, bounds(), 1.0, SP, AR)
    assert (m.confirmed_count, m.unconfirmed_count, m.recent_count) == (1, 2, 3)
    assert (m.center_lat, m.center_lng) == (41.0, -82.0)
    assert m.latest_observation_id == 3


def test_few_observers_give_no_growth_signal():
    recs = [rec(1, None, None, user=1)]
    m = spread_metrics(recs, {}, bounds(), 0.62, SP, AR)
    assert m.observer_growth == 1.0
    assert m.spread_score == 0.0
    assert not m.shows_spread


def test_guard_does_not_block_real_growth():
    recs = [rec(i, None, None, user=i) for i in range(1, 4)]
    recs.append(rec(10, None, None, on="2026-10-25", user=100))
    m = spread_metrics(recs, {}, bounds(), 1.0, SP, AR)
    assert (m.observers_current, m.observers_prior) == (3, 1)
    assert m.observer_growth == 3.0


def test_flat_observer_count_gives_no_growth_when_effort_dropped():
    recs = [rec(i, None, None, user=i) for i in range(1, 6)]
    recs += [rec(10 + i, None, None, on="2026-10-25", user=100 + i) for i in range(5)]
    m = spread_metrics(recs, {}, bounds(), 0.62, SP, AR)
    assert (m.observers_current, m.observers_prior) == (5, 5)
    assert m.observer_growth == 1.0
    assert not m.shows_spread
