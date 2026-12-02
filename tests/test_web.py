from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app.models import SpeciesAssessment
from app.state import ObservationRecord, ObservationStore
from app.triage import TriageStore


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
    monkeypatch.setattr(m, "triage", TriageStore(path=str(tmp_path / "triage.json")))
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
    assert body["counts"] == {
        "threat": 1, "new": 0, "alert": 0, "starred": 0, "dismissed": 0,
    }
    assert body["assessments"][0]["triage"] == ""
    assert body["assessments"][0]["clusters"] == []
    obs = body["assessments"][0]["observations"]
    assert [o["observation_id"] for o in obs] == [1, 2]    # both nearby, newest first
    assert all(o["distance_mi"] < 50 and o["observed_on"] for o in obs)
    assert body["window_days"] == m.cfg.discovery.recent_window_days
    assert body["error"] is None


def test_results_unknown_town_404(web):
    r = web.get("/api/results", params={"town": "Nowhereville", "state": "OH"})
    assert r.status_code == 404
    assert r.json()["error"] == "Unknown Ohio city: 'Nowhereville'"


def test_results_reject_non_ohio_state(web):
    for state in ("CO", "ZZ", "GA"):
        r = web.get("/api/results", params={"town": "Columbus", "state": state})
        assert r.status_code == 404
        assert r.json()["error"] == "Only Ohio cities are supported"


def test_results_town_without_state_resolves_in_ohio(web):
    body = web.get("/api/results", params={"town": "Columbus"}).json()
    assert body["center"]["state"] == "OH"


def test_results_ohio_city_with_nothing_nearby(web):
    r = web.get("/api/results", params={"town": "Cincinnati", "state": "OH", "radius_mi": 5})
    assert r.status_code == 200
    assert r.json()["assessments"] == [] and r.json()["error"] is None


def test_towns_only_ohio(web):
    for q in ("col", "springfield", "portland", "columbus, ga"):
        hits = web.get("/api/towns", params={"q": q}).json()
        assert all(t["state"] == "OH" for t in hits), (q, hits)
    assert web.get("/api/towns", params={"q": "columbus, ga"}).json() == []
    assert any(t["city"] == "Columbus" for t in web.get("/api/towns", params={"q": "colum"}).json())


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
    r = web.get("/api/results", params={"town": "Toledo", "state": "OH"})
    body = r.json()
    assert r.status_code == 200
    assert body["pending"] is True and body["error"] is None
    assert body["assessments"] == []


def test_results_not_pending_after_check(web):
    assert web.get("/api/results").json()["pending"] is False


def test_page_labels_potential_threats_and_hides_score(web):
    body = web.get("/").text
    assert "Potential threats" in body
    assert "New species" not in body
    assert "spread_score" not in body and "'score '" not in body


def test_triage_star_and_dismiss(web):
    r = web.post("/api/triage", json={"taxon_id": 100, "status": "starred"})
    assert r.json() == {"taxon_id": 100, "status": "starred"}
    body = web.get("/api/results").json()
    assert body["assessments"][0]["triage"] == "starred"
    assert body["counts"]["starred"] == 1

    web.post("/api/triage", json={"taxon_id": 100, "status": "dismissed"})
    body = web.get("/api/results").json()
    assert body["assessments"][0]["triage"] == "dismissed"
    assert body["counts"]["threat"] == 0 and body["counts"]["dismissed"] == 1

    web.post("/api/triage", json={"taxon_id": 100, "status": "none"})
    assert web.get("/api/results").json()["assessments"][0]["triage"] == ""


def test_triage_rejects_bad_input(web):
    assert web.post("/api/triage", json={"taxon_id": "x", "status": "starred"}).status_code == 400
    assert web.post("/api/triage", json={"taxon_id": 1, "status": "loved"}).status_code == 400


def test_triage_sort_starred_first_dismissed_last(web):
    m.store.add([
        _record(10, 300, 39.95, -83.02, 1),
        _record(11, 400, 39.94, -83.03, 1),
    ])
    m.poller.assessments = [
        _assessment(100, "A"), _assessment(300, "B"), _assessment(400, "C"),
    ]
    web.post("/api/triage", json={"taxon_id": 100, "status": "dismissed"})
    web.post("/api/triage", json={"taxon_id": 400, "status": "starred"})
    ids = [a["taxon_id"] for a in web.get("/api/results").json()["assessments"]]
    assert ids == [400, 300, 100]


def test_results_include_cluster_observations(web):
    m.store.add([_record(5, 100, 39.965, -83.005, 1)])   # 3 Columbus sightings
    a = _assessment(100, "Columbus Bug")
    a.has_cluster = True
    a.priority = "ALERT"
    m.poller.assessments = [a]
    item = web.get("/api/results").json()["assessments"][0]
    assert len(item["clusters"]) == 1
    c = item["clusters"][0]
    assert c["count"] == 3
    obs = c["observations"]
    assert [o["observation_id"] for o in obs] == [5, 1, 2]   # newest first
    assert all(o["url"].startswith("https://www.inaturalist.org/observations/") for o in obs)
    assert all(o["observed_on"] for o in obs)


def test_single_nearby_sighting_has_no_observation_dropdown(web):
    m.poller.assessments = [_assessment(200, "Cleveland Bug", "new")]
    body = web.get("/api/results", params={"town": "Cleveland", "state": "OH"}).json()
    item = body["assessments"][0]
    assert item["nearby_count"] == 1 and item["observations"] == []


def test_observations_exclude_old_and_far_sightings(web):
    m.store.add([
        _record(20, 100, 39.96, -83.0, 60),      # outside the current window
        _record(21, 100, 41.50, -81.69, 1),      # Cleveland, outside 50 mi
    ])
    obs = web.get("/api/results").json()["assessments"][0]["observations"]
    assert [o["observation_id"] for o in obs] == [1, 2]
