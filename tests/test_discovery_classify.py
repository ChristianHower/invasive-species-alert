from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.config import Discovery
from app.discovery import Classified, classify, update_new_track
from app.inaturalist import SpeciesCount
from app.threats import ThreatEntry, ThreatIndex

RULES = Discovery()
NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


def sc(tid, rank="species", anc=None):
    return SpeciesCount(tid, f"Sp{tid}", "", rank, anc or [], 5)


def idx():
    return ThreatIndex([ThreatEntry(id=100, name="Threat")])


def tracks(res):
    return {c.candidate.taxon_id: c.track for c in res}


def test_threat_by_id_and_by_ancestor():
    res = classify([sc(100), sc(7, anc=[100])], {100: 9999, 7: 9999}, idx(), {}, RULES)
    assert tracks(res) == {100: "threat", 7: "threat"}
    assert res[0].threat.id == 100


def test_new_by_count():
    res = classify([sc(1), sc(2)], {1: 25, 2: 26}, idx(), {}, RULES)
    assert tracks(res) == {1: "new"}


def test_new_by_membership_past_threshold():
    res = classify([sc(1)], {1: 500}, idx(), {1: {}}, RULES)
    assert tracks(res) == {1: "new"}


def test_genus_rank_dropped():
    assert classify([sc(1, rank="genus")], {1: 1}, idx(), {}, RULES) == []


def test_missing_baseline_dropped():
    assert classify([sc(1)], {}, idx(), {}, RULES) == []


def test_threat_beats_new_track():
    nt = {100: {"since": NOW.isoformat(), "last_spread_at": NOW.isoformat()}}
    res = classify([sc(100)], {100: 3}, idx(), nt, RULES)
    assert tracks(res) == {100: "threat"}
    assert update_new_track(nt, res, {}, {100: 3}, NOW, RULES) == {}


def _entry(days):
    t = (NOW - timedelta(days=days)).isoformat()
    return {"since": t, "last_spread_at": t}


def test_graduation():
    nt = {1: _entry(91), 2: _entry(89), 3: _entry(91)}
    out = update_new_track(nt, [], {3: True}, {}, NOW, RULES)
    assert set(out) == {2, 3}
    assert out[3]["last_spread_at"] == NOW.isoformat()


def test_update_does_not_mutate_input():
    nt = {1: _entry(91), 3: _entry(10)}
    snapshot = {k: dict(v) for k, v in nt.items()}
    cl = [Classified(sc(5), "new", None)]
    out = update_new_track(nt, cl, {3: True}, {5: 1}, NOW, RULES)
    assert nt == snapshot
    assert set(out) == {3, 5}
