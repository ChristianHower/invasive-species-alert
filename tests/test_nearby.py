from __future__ import annotations

from datetime import date

from app.models import SpeciesAssessment
from app.nearby import filter_near
from app.state import ObservationRecord

COL = (39.99226, -82.99188)
CLE = (41.4993, -81.6944)
START = date(2026, 11, 2)


def assessment(tid):
    return SpeciesAssessment(
        taxon_id=tid, scientific_name=f"Sci {tid}", common_name=f"Com {tid}",
        track="new", priority="WATCH", reason="r", recent_count=1,
        all_time_count=1, new_cells=0, cells_current=1, observers_current=1,
        observers_prior=0, observer_growth=0.0, has_cluster=False,
        spread_score=0.0, confirmed_count=0, unconfirmed_count=0,
        threat_source="", latest_observation_url="", center_lat=None,
        center_lng=None, assessed_at="2026-11-16T00:00:00+00:00",
    )


def rec(tid, pt, day="2026-11-10", oid=1):
    lat, lng = pt if pt else (None, None)
    return ObservationRecord(
        observation_id=oid, taxon_id=tid, observed_species="x", place_guess="",
        latitude=lat, longitude=lng, observed_on=day,
        created_at=day + "T00:00:00Z" if day else "", window_ts="",
    )


def test_only_taxa_with_current_sightings_in_radius():
    recs = {
        1: [rec(1, COL, oid=1), rec(1, COL, oid=2), rec(1, CLE, oid=3)],
        2: [rec(2, CLE, oid=4)],
        3: [rec(3, COL, day="2026-10-01", oid=5)],
        4: [rec(4, None, oid=6)],
    }
    out = filter_near(
        [assessment(i) for i in (1, 2, 3, 4)],
        lambda t: recs.get(t, []), COL[0], COL[1], 50, START,
    )
    assert [o["taxon_id"] for o in out] == [1]
    assert out[0]["nearby_count"] == 2


def test_preserves_rank_order():
    recs = {i: [rec(i, COL, oid=i)] for i in (5, 3, 9)}
    out = filter_near(
        [assessment(i) for i in (5, 3, 9)],
        lambda t: recs[t], COL[0], COL[1], 50, START,
    )
    assert [o["taxon_id"] for o in out] == [5, 3, 9]
