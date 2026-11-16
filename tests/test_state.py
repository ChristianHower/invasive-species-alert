from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app.state import ObservationRecord, ObservationStore


def _rec(oid=1, ts=None, **kw):
    ts = ts or datetime.now(timezone.utc).isoformat()
    base = dict(
        observation_id=oid, taxon_id=7, observed_species="X y",
        place_guess="Here", latitude=40.0, longitude=-82.9,
        observed_on="2026-11-01", created_at=ts, window_ts=ts,
        user_id=3, quality_grade="research",
    )
    base.update(kw)
    return ObservationRecord(**base)


def test_round_trip(tmp_path):
    p = str(tmp_path / "s.json")
    s = ObservationStore(p)
    s.add([_rec(1), _rec(2)])
    s.set_baseline(7, 100, "2026-11-01T00:00:00+00:00", lookback_count=5)
    s.record_cells(7, {"1:2": "2026-11-01"}, seeded=True)
    s.set_last_alert(7, "2026-11-02T00:00:00+00:00", 2.5, ["1:2"])
    s.new_track = {9: {"since": "a", "last_spread_at": "b"}}
    s.save()
    t = ObservationStore(p)
    assert len(t) == 2
    assert t.all_records() == s.all_records()
    assert t.get_baseline(7) == s.get_baseline(7)
    assert t.get_baseline(7)["lookback_count"] == 5
    assert t.get_cell_history(7) == {"1:2": {"first_seen": "2026-11-01", "seeded": True}}
    assert t.get_last_alert(7) == {
        "at": "2026-11-02T00:00:00+00:00", "score": 2.5, "cells": ["1:2"]}
    assert t.new_track == {9: {"since": "a", "last_spread_at": "b"}}
    assert all(isinstance(k, int) for k in t.new_track)


def test_is_new_store(tmp_path):
    p = str(tmp_path / "s.json")
    s = ObservationStore(p)
    assert s.is_new_store is True
    s.save()
    assert ObservationStore(p).is_new_store is False


def test_record_cells_keeps_first(tmp_path):
    s = ObservationStore(str(tmp_path / "s.json"))
    s.record_cells(1, {"a": "2026-11-01"}, seeded=True)
    s.record_cells(1, {"a": "2026-11-10", "b": "2026-11-10"}, seeded=False)
    h = s.get_cell_history(1)
    assert h["a"] == {"first_seen": "2026-11-01", "seeded": True}
    assert h["b"] == {"first_seen": "2026-11-10", "seeded": False}


def test_prune_keeps_cell_history(tmp_path):
    s = ObservationStore(str(tmp_path / "s.json"), retention_days=56)
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    s.add([_rec(1, ts=old), _rec(2)])
    s.record_cells(7, {"a": "2026-09-01"}, seeded=False)
    s.new_track = {7: {"since": "x", "last_spread_at": "y"}}
    s.prune()
    assert [r.observation_id for r in s.all_records()] == [2]
    assert "a" in s.get_cell_history(7)
    assert 7 in s.new_track


def test_loads_old_format_store(tmp_path):
    p = tmp_path / "s.json"
    rec = _rec(1).to_dict()
    del rec["user_id"], rec["quality_grade"]
    p.write_text(json.dumps({"records": [rec], "cooldowns": {"x": "2099-01-01"}}))
    s = ObservationStore(str(p))
    assert len(s) == 1
    assert s.all_records()[0].user_id == 0
    assert s.is_new_store is True  # no cell_history => upgrade cold start


def test_store_saved_by_new_code_is_not_cold(tmp_path):
    p = str(tmp_path / "s.json")
    ObservationStore(p).save()
    assert ObservationStore(p).is_new_store is False


def test_add_returns_only_new(tmp_path):
    s = ObservationStore(str(tmp_path / "s.json"))
    r = _rec(1)
    assert s.add([r]) == [r]
    assert s.add([r]) == []
    assert s.records_for_taxon(7) == [r]
