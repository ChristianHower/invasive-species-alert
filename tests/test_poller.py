from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from app.config import Config, Discovery, EmailConfig, AlertRules, Spread
from app.inaturalist import SpeciesCount
from app.models import SpeciesAssessment
from app.notifiers import EmailNotifier
from app.poller import Poller
from app.state import ObservationStore
from app.threats import ThreatEntry, ThreatIndex
from tests.fakes import FakeClient, RecordingNotifier, raw_obs

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
LANTERNFLY = 324726
HONEYBEE = 47219
NEWSP = 900001


def make_cfg() -> Config:
    return Config(
        poll_interval_seconds=900, place_id=31, area_name="Ohio",
        threat_list_path="", default_town="Columbus", default_state="OH",
        default_radius_mi=50, discovery=Discovery(), spread=Spread(),
        alert_rules=AlertRules(), email=EmailConfig(), legacy_taxa=[],
    )


def cand(tid, name, count=3):
    return SpeciesCount(tid, f"Sci {tid}", name, "species", [], count)


def make_store(tmp_path, warm: bool) -> ObservationStore:
    path = str(tmp_path / "store.json")
    if warm:
        seed = ObservationStore(path, place_id=31)
        seed.mark_seeded()
        seed.save()
    return ObservationStore(path, place_id=31)


def make_poller(tmp_path, client, warm=True):
    notifier = RecordingNotifier()
    index = ThreatIndex([ThreatEntry(LANTERNFLY, "Lycorma delicatula", "USDA")])
    store = make_store(tmp_path, warm)
    p = Poller(make_cfg(), store, [notifier], client, index, now_fn=lambda: NOW)
    return p, notifier, store


def run(coro):
    return asyncio.run(coro)


def test_cold_start_no_spread_alerts_no_sightings(tmp_path):
    c = FakeClient()
    c.candidates = [cand(LANTERNFLY, "Spotted Lanternfly")]
    c.all_time = {LANTERNFLY: 200}
    c.observations = [
        raw_obs(1, LANTERNFLY, 40.0, -83.0, "2026-11-10"),
        raw_obs(2, LANTERNFLY, 40.5, -83.0, "2026-11-11"),
        raw_obs(3, LANTERNFLY, 41.0, -83.0, "2026-11-12"),
    ]
    p, n, store = make_poller(tmp_path, c, warm=False)
    run(p.run_cycle())
    assert n.sightings == []
    (a,) = p.assessments
    assert a.new_cells == 0 and a.priority == "WATCH"
    hist = store.get_cell_history(LANTERNFLY)
    assert len(hist) == 3 and all(h["seeded"] for h in hist.values())


def test_established_species_excluded(tmp_path):
    c = FakeClient()
    c.candidates = [cand(LANTERNFLY, "Spotted Lanternfly"), cand(HONEYBEE, "Honey Bee", 500)]
    c.all_time = {LANTERNFLY: 200, HONEYBEE: 11510}
    p, _, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    assert [a.taxon_id for a in p.assessments] == [LANTERNFLY]
    assert HONEYBEE not in c.observed_taxa


def new_species_client():
    c = FakeClient()
    c.candidates = [cand(NEWSP, "Newbug", 1)]
    c.all_time = {NEWSP: 2}
    c.lookback = {NEWSP: 2}
    c.observations = [raw_obs(10, NEWSP, 40.0, -83.0, "2026-11-12")]
    return c


def test_first_arrival_alert_dispatched_once(tmp_path):
    c = new_species_client()
    p, n, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    assert len(n.alerts) == 1 and n.alerts[0].priority == "ALERT"
    run(p.run_cycle())
    assert len(n.alerts) == 1
    assert p.total_alerts == 1 and len(p.recent_alerts) == 1


def test_spread_into_new_cell_realerts(tmp_path):
    c = new_species_client()
    p, n, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    c.observations.append(raw_obs(11, NEWSP, 41.0, -83.0, "2026-11-14"))
    run(p.run_cycle())
    assert len(n.alerts) == 2


def test_sightings_streamed_on_warm_cycle(tmp_path):
    c = new_species_client()
    p, n, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    c.observations.append(raw_obs(11, NEWSP, 41.0, -83.0, "2026-11-14"))
    run(p.run_cycle())
    assert [t.observation_id for t in n.sightings] == [10, 11]
    assert n.sightings[-1].track == "new"
    assert p.total_sightings == 2


def test_cycle_api_failure_keeps_previous_assessments(tmp_path):
    c = new_species_client()
    p, n, store = make_poller(tmp_path, c)
    run(p.run_cycle())
    before = p.assessments
    assert before and p.last_poll_error is None
    c.fail = httpx.HTTPStatusError(
        "boom", request=httpx.Request("GET", "http://x"), response=httpx.Response(500)
    )
    run(p.run_cycle())
    assert p.assessments is before
    assert p.last_poll_error.startswith("HTTPStatusError")
    assert len(n.assessments) == 1
    ObservationStore(store.path)  # still loadable


def test_assessments_broadcast_each_cycle(tmp_path):
    c = new_species_client()
    p, n, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    run(p.run_cycle())
    assert len(n.assessments) == 2


def test_email_subject_format(monkeypatch):
    cfg = EmailConfig(enabled=True, recipients=["a@b.c"], from_address="x@y.z")
    em = EmailNotifier(cfg)
    sent = []
    monkeypatch.setattr(em, "_send_sync", lambda msg: sent.append(msg))
    a = SpeciesAssessment(
        taxon_id=1, scientific_name="Lycorma delicatula", common_name="Spotted Lanternfly",
        track="threat", priority="ALERT", reason="Spread into 2 new areas",
        recent_count=5, all_time_count=100, new_cells=2, cells_current=3,
        observers_current=2, observers_prior=1, observer_growth=2.0, has_cluster=False,
        spread_score=2.0, confirmed_count=1, unconfirmed_count=4, threat_source="USDA",
        latest_observation_url="https://www.inaturalist.org/observations/9",
        center_lat=40.0, center_lng=-83.0, assessed_at=NOW.isoformat(),
    )
    run(em.notify_alert(a))
    (msg,) = sent
    assert msg["Subject"] == "[Invasive species ALERT] Spotted Lanternfly — Spread into 2 new areas"
    body = msg.get_content()
    assert "USDA" in body and "observations/9" in body and "google.com/maps" in body


def _boom():
    return httpx.HTTPStatusError(
        "boom", request=httpx.Request("GET", "http://x"), response=httpx.Response(500)
    )


def test_sightings_not_lost_when_cycle_fails_after_observations(tmp_path):
    c = new_species_client()
    p, n, _ = make_poller(tmp_path, c)
    run(p.run_cycle())
    c.observations.append(raw_obs(11, NEWSP, 41.0, -83.0, "2026-11-14"))
    orig = c.fetch_total_observations

    async def failing(region, d1, d2):
        raise _boom()

    c.fetch_total_observations = failing
    run(p.run_cycle())
    assert p.last_poll_error.startswith("HTTPStatusError")
    assert [t.observation_id for t in n.sightings] == [10]
    c.fetch_total_observations = orig
    run(p.run_cycle())
    assert [t.observation_id for t in n.sightings] == [10, 11]


def test_failed_cold_cycle_keeps_cold_start(tmp_path):
    c = FakeClient()
    c.candidates = [cand(LANTERNFLY, "Spotted Lanternfly")]
    c.all_time = {LANTERNFLY: 200}
    c.observations = [
        raw_obs(1, LANTERNFLY, 40.0, -83.0, "2026-11-10"),
        raw_obs(2, LANTERNFLY, 41.0, -83.0, "2026-11-11"),
    ]
    c.fail = _boom()
    p, n, store = make_poller(tmp_path, c, warm=False)
    run(p.run_cycle())
    assert p.last_poll_error
    c.fail = None
    run(p.run_cycle())
    assert n.sightings == []
    (a,) = p.assessments
    assert a.new_cells == 0
    hist = store.get_cell_history(LANTERNFLY)
    assert len(hist) == 2 and all(h["seeded"] for h in hist.values())


def test_observation_on_lookback_edge_streamed_once(tmp_path):
    c = FakeClient()
    c.candidates = [cand(NEWSP, "Newbug", 1)]
    c.all_time = {NEWSP: 2}
    c.lookback = {NEWSP: 2}
    edge = (NOW.date() - timedelta(days=56)).isoformat()
    c.observations = [raw_obs(10, NEWSP, 40.0, -83.0, edge)]
    p, n, _ = make_poller(tmp_path, c)
    for _ in range(3):
        run(p.run_cycle())
    assert [t.observation_id for t in n.sightings] == [10]


def test_completed_cold_cycle_marks_store_warm(tmp_path):
    c = new_species_client()
    p, _, store = make_poller(tmp_path, c, warm=False)
    run(p.run_cycle())
    assert ObservationStore(store.path, place_id=31).is_new_store is False


def test_threat_first_tracked_on_warm_store_does_not_spread_alert(tmp_path):
    c = FakeClient()
    c.candidates = [cand(LANTERNFLY, "Spotted Lanternfly")]
    c.all_time = {LANTERNFLY: 200}
    c.observations = [
        raw_obs(1, LANTERNFLY, 40.0, -83.0, "2026-11-10"),
        raw_obs(2, LANTERNFLY, 41.0, -83.0, "2026-11-11"),
        raw_obs(3, LANTERNFLY, 42.0, -83.0, "2026-11-12"),
    ]
    p, n, store = make_poller(tmp_path, c, warm=True)
    run(p.run_cycle())
    (a,) = p.assessments
    assert a.new_cells == 0 and a.priority == "WATCH"
    assert n.alerts == []
    assert all(h["seeded"] for h in store.get_cell_history(LANTERNFLY).values())


def test_new_track_taxon_on_warm_store_keeps_real_first_seen(tmp_path):
    c = new_species_client()
    p, _, store = make_poller(tmp_path, c)
    run(p.run_cycle())
    assert not any(h["seeded"] for h in store.get_cell_history(NEWSP).values())


def test_unknown_all_time_count_is_dropped_without_alert(tmp_path):
    c = FakeClient()
    c.candidates = [cand(NEWSP, "Newbug", 1)]
    c.observations = [raw_obs(10, NEWSP, 40.0, -83.0, "2026-11-12")]
    # all_time has no entry: the fake (like the API) reports 0
    p, n, store = make_poller(tmp_path, c)
    run(p.run_cycle())
    assert p.assessments == [] and n.alerts == []
    assert store.get_baseline(NEWSP) is None


class _BadStore:
    """Wraps a real store; save() fails while `fail` is set."""

    def __init__(self, inner):
        self._inner = inner
        self.fail = True

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def save(self):
        if self.fail:
            raise OSError("disk full")
        self._inner.save()


def test_save_oserror_sets_error_and_recovers(tmp_path):
    c = new_species_client()
    p, _, store = make_poller(tmp_path, c)
    bad = _BadStore(store)
    bad.fail = False
    p.store = bad
    run(p.run_cycle())
    assert p.last_poll_error is None
    bad.fail = True
    run(p.run_cycle())  # no new records, so the failure is at the end-of-cycle save
    assert p.last_poll_error.startswith("OSError")
    bad.fail = False
    run(p.run_cycle())
    assert p.last_poll_error is None
