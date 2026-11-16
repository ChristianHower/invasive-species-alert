from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app.models import SpeciesAssessment
from app.state import ObservationRecord, ObservationStore


def _assessment(tid: int, name: str, track: str = "threat") -> SpeciesAssessment:
    return SpeciesAssessment(
        taxon_id=tid, scientific_name=f"Sci {tid}", common_name=name, track=track,
        priority="WATCH", reason="seeded", recent_count=3, all_time_count=10,
        new_cells=1, cells_current=2, observers_current=2, observers_prior=1,
        observer_growth=1.0, has_cluster=False, spread_score=1.0,
        confirmed_count=2, unconfirmed_count=1, threat_source="", 
        latest_observation_url="https://www.inaturalist.org/observations/1",
        center_lat=39.96, center_lng=-83.0, assessed_at="2026-11-16T00:00:00+00:00",
    )


def _record(oid: int, tid: int, lat: float, lng: float, days_ago: int) -> ObservationRecord:
    d = (datetime.now(timezone.utc) - timedelta(days=days_ago)).date().isoformat()
    return ObservationRecord(
        observation_id=oid, taxon_id=tid, observed_species="x", place_guess="",
        latitude=lat, longitude=lng, observed_on=d, created_at=d + "T08:00:00+00:00",
        window_ts=d + "T08:00:00+00:00",
    )


class _Boom:
    def __getattr__(self, name):
        def _raise(*a, **k):
            raise AssertionError(f"network call: {name}")
        return _raise


@pytest.fixture
def web(tmp_path, monkeypatch):
    async def _noop():
        return None

    store = ObservationStore(path=str(tmp_path / "seen.json"), retention_days=56)
    store.add([
        _record(1, 100, 39.96, -83.0, 2),      # Columbus
        _record(2, 100, 39.97, -83.01, 3),
        _record(3, 200, 41.50, -81.69, 2),     # Cleveland
    ])
    monkeypatch.setattr(m, "store", store)
    monkeypatch.setattr(m.poller, "store", store)
    monkeypatch.setattr(m.poller, "start", lambda: None)
    monkeypatch.setattr(m.poller, "stop", _noop)
    monkeypatch.setattr(m.poller, "client", _Boom())
    monkeypatch.setattr(m.poller, "assessments", [
        _assessment(100, "Columbus Bug"), _assessment(200, "Cleveland Bug", "new"),
    ])
    monkeypatch.setattr(m.poller, "ever_succeeded", True)
    monkeypatch.setattr(m.poller, "recent_alerts", [])
    monkeypatch.setattr(m.poller, "bounds", None)
    with TestClient(m.app) as c:
        yield c


def test_results_default_columbus(web):
    body = web.get("/api/results").json()
    assert body["center"]["city"] == "Columbus"
    assert body["radius_mi"] == 50
    ids = [a["taxon_id"] for a in body["assessments"]]
    assert ids == [100]
    assert body["assessments"][0]["nearby_count"] == 2
    assert body["counts"] == {"threat": 1, "new": 0, "alert": 0}
    assert body["error"] is None


def test_results_unknown_town_404(web):
    r = web.get("/api/results", params={"town": "Nowhereville", "state": "ZZ"})
    assert r.status_code == 404
    assert r.json()["error"] == "Unknown town: 'Nowhereville'"


def test_results_outside_area(web):
    r = web.get("/api/results", params={"town": "Denver", "state": "CO"})
    assert r.status_code == 200
    assert r.json()["error"] == "Outside the monitored area (Ohio, USA)"
    assert r.json()["assessments"] == []


def test_results_empty_but_inside_area_has_no_error(web):
    m.poller.assessments = []
    body = web.get("/api/results").json()
    assert body["assessments"] == [] and body["error"] is None


def test_results_no_since_param_effect(web):
    assert web.get("/api/results?since=2008-01-01").json() == web.get("/api/results").json()


def test_results_radius_clamped(web):
    assert web.get("/api/results?radius_mi=9999").json()["radius_mi"] == 500
    assert web.get("/api/results?radius_mi=0").json()["radius_mi"] == 1


def test_healthz_fields(web):
    body = web.get("/healthz").json()
    for k in ("status", "last_poll_at", "last_poll_error", "total_alerts",
              "total_sightings", "observations_in_window", "connected_clients",
              "place_id", "threat_list_size", "tracks", "alerting_now"):
        assert k in body, k
    assert body["tracks"] == {"threat": 1, "new": 1}
    assert body["alerting_now"] == 0
    assert body["observations_in_window"] == 3


def test_test_alert_dispatches(web):
    r = web.get("/test-alert")
    assert r.json()["dispatched"] is True
    assert m.poller.recent_alerts[-1]["priority"] == "ALERT"


def test_test_sighting_dispatches(web):
    assert web.get("/test-sighting").json()["dispatched"] is True


def test_page_has_no_date_picker(web):
    body = web.get("/").text
    assert 'id="threats"' in body and 'id="new-species"' in body
    assert "from-date" not in body


def test_results_pending_before_first_check(web):
    m.poller.assessments = []
    m.poller.ever_succeeded = False
    r = web.get("/api/results", params={"town": "Denver", "state": "CO"})
    body = r.json()
    assert r.status_code == 200
    assert body["pending"] is True and body["error"] is None
    assert body["assessments"] == []


def test_results_not_pending_after_check(web):
    assert web.get("/api/results").json()["pending"] is False
