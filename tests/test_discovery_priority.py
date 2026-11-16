from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.config import Spread
from app.discovery import Classified, SpreadMetrics, decide, rank, should_alert
from app.inaturalist import SpeciesCount
from app.models import SpeciesAssessment
from app.threats import ThreatEntry

SP = Spread()
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)


def cand():
    return SpeciesCount(
        taxon_id=1, scientific_name="Sci x", common_name="Com", rank="species",
        ancestor_ids=[], recent_count=5,
    )


def classified(track="new"):
    threat = ThreatEntry(id=1, name="x", source="USDA") if track == "threat" else None
    return Classified(candidate=cand(), track=track, threat=threat)


def metrics(score=0.0, new_cells=(), growth=1.0, cluster=False, confirmed=0, recent=5, obs_id=None):
    return SpreadMetrics(
        cells_current=set(new_cells) | {"z"}, new_cells=set(new_cells),
        observers_current=3, observers_prior=1, observer_growth=growth,
        has_cluster=cluster, spread_score=score, recent_count=recent,
        confirmed_count=confirmed, unconfirmed_count=recent - confirmed,
        center_lat=40.0, center_lng=-83.0, latest_observation_id=obs_id,
    )


def run(track="new", all_time=3, lookback=3, **kw):
    return decide(classified(track), metrics(**kw), all_time, lookback, "Ohio", NOW.isoformat(), SP)


def test_first_arrival_alerts():
    a = run(score=0.0)
    assert a.priority == "ALERT"
    assert a.reason == "First record in Ohio (UNCONFIRMED ID)"
    assert run(score=0.0, confirmed=5).reason == "First record in Ohio"


def test_first_arrival_needs_lookback_count():
    assert run(lookback=None, score=0.0).priority == "WATCH"


def test_first_arrival_not_for_threats():
    assert run(track="threat", score=0.0).priority == "WATCH"


def test_threshold_both_tracks():
    for t in ("new", "threat"):
        assert run(track=t, all_time=50, lookback=3, score=2.0).priority == "ALERT"
        assert run(track=t, all_time=50, lookback=3, score=1.99).priority == "WATCH"


def test_reason_copy():
    a = run(all_time=50, new_cells=("a", "b"), growth=3.14, cluster=True, confirmed=5)
    assert a.reason == "Spread into 2 new areas; observers up 3.1x; clustered sightings"
    assert run(all_time=50, new_cells=("a",), confirmed=5).reason == "Spread into 1 new area"
    assert run(all_time=50, confirmed=5).reason == "No recent spread"
    assert run(all_time=50).reason == "No recent spread (UNCONFIRMED ID)"


def test_assessment_fields():
    a = run(track="threat", all_time=50, new_cells=("a",), obs_id=99)
    assert a.threat_source == "USDA"
    assert a.latest_observation_url == "https://www.inaturalist.org/observations/99"
    assert a.new_cells == 1 and a.cells_current == 2 and a.recent_count == 5
    assert run(all_time=50).threat_source == "" and run(all_time=50).latest_observation_url == ""


def test_rank_order():
    def mk(tid, pri, score, rc):
        a = run(all_time=50, score=score, recent=rc)
        a.taxon_id, a.priority = tid, pri
        return a
    out = rank([mk(1, "WATCH", 5, 9), mk(2, "ALERT", 2, 1), mk(3, "ALERT", 3, 1), mk(4, "ALERT", 3, 4)])
    assert [a.taxon_id for a in out] == [4, 3, 2, 1]


def alert_a(priority="ALERT", score=3.0):
    a = run(all_time=50, score=score)
    a.priority = priority
    return a


def test_should_alert_matrix():
    last = {"at": (NOW - timedelta(hours=1)).isoformat(), "score": 3.0, "cells": ["a"]}
    old = {"at": (NOW - timedelta(hours=30)).isoformat(), "score": 3.0, "cells": ["a"]}
    assert should_alert(alert_a("WATCH"), {"a"}, None, NOW, 24) is False
    assert should_alert(alert_a(), {"a"}, None, NOW, 24) is True
    assert should_alert(alert_a(), {"a"}, last, NOW, 24) is False
    assert should_alert(alert_a(), {"a", "b"}, last, NOW, 24) is True
    assert should_alert(alert_a(score=3.5), {"a"}, old, NOW, 24) is True
    assert should_alert(alert_a(score=3.0), {"a"}, old, NOW, 24) is False


def test_first_arrival_needs_nonzero_all_time():
    assert run(all_time=0, lookback=0, score=0.0).priority == "WATCH"
