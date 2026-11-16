"""Background polling loop: the introduced-species discovery cycle.

Each cycle (see the design spec, section 6.2):
  1. Fetch introduced species with recent observations in the region.
  2. Refresh stale all-time baselines.
  3. Classify candidates onto the threat / new tracks.
  4. Fetch all-time and lookback counts for new-track taxa, then their
     observations; stream genuinely new sightings (not on a cold start).
  5. Measure overall observation effort (current vs prior window).
  6. Record grid cells and compute spread metrics per tracked taxon.
  7. Update new-track membership, decide priorities and rank.
  8. Dispatch alerts that pass the re-alert rules; broadcast assessments.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Set

from .config import Config
from .discovery import (
    WindowBounds,
    cells_by_first_seen,
    classify,
    decide,
    effort_ratio,
    rank,
    should_alert,
    spread_metrics,
    update_new_track,
    window_bounds,
)
from .models import SpeciesAssessment, Threat
from .notifiers import Notifier
from .state import ObservationStore
from .threats import ThreatIndex, validate_threat_list


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Poller:
    def __init__(
        self,
        cfg: Config,
        store: ObservationStore,
        notifiers: List[Notifier],
        client,
        threats: ThreatIndex,
        now_fn: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.notifiers = notifiers
        self.client = client
        self.threats = threats
        self.now_fn = now_fn
        self._task: Optional[asyncio.Task] = None
        self._stop: Optional[asyncio.Event] = None  # created inside the running loop
        self._first_cycle = True
        self.ever_succeeded: bool = False

        # Lightweight status, surfaced on the web page for reassurance.
        self.last_poll_at: Optional[str] = None
        self.last_poll_error: Optional[str] = None
        self.total_alerts: int = 0
        self.total_sightings: int = 0
        self.recent_sightings: List[dict] = []
        self.recent_alerts: List[dict] = []
        self.assessments: List[SpeciesAssessment] = []
        self.bounds: Optional[WindowBounds] = None

    def start(self) -> None:
        if self._task is None:
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="inat-poller")

    async def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._task:
            await self._task
            self._task = None

    async def _run(self) -> None:
        if self._stop is None:
            self._stop = asyncio.Event()
        try:
            await validate_threat_list(self.threats, self.client.fetch_taxon)
        except Exception as exc:  # validation must never block polling
            print(f"[poller] threat list validation failed: {exc}", flush=True)
        while not self._stop.is_set():
            try:
                await self.run_cycle()
            except Exception as exc:  # the loop must outlive any single cycle
                self.last_poll_error = f"{type(exc).__name__}: {exc}"
                print(f"[poller] unexpected error: {self.last_poll_error}", flush=True)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.cfg.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass  # normal: interval elapsed, poll again

    # ---- one cycle --------------------------------------------------------
    async def run_cycle(self) -> None:
        now = self.now_fn()
        self.last_poll_at = now.isoformat()
        # Cold stays set until a cycle completes successfully (spec 6.5).
        cold = self.store.is_new_store and self._first_cycle
        try:
            result = await self._assess(now, cold)
        except Exception as exc:  # network / API hiccup shouldn't kill the loop
            self.last_poll_error = f"{type(exc).__name__}: {exc}"
            print(f"[poller] cycle error: {self.last_poll_error}", flush=True)
            return
        ranked, cells_by_taxon, sightings = result
        self.assessments = ranked

        for threat in sightings:
            await self._stream_sighting(threat)

        for a in ranked:
            cells = cells_by_taxon[a.taxon_id]
            last = self.store.get_last_alert(a.taxon_id)
            if should_alert(a, cells, last, now, self.cfg.alert_rules.cooldown_hours):
                merged = cells | set(last["cells"] if last else [])
                self.store.set_last_alert(
                    a.taxon_id, now.isoformat(), a.spread_score, sorted(merged)
                )
                await self._dispatch_alert(a)

        for notifier in self.notifiers:
            try:
                await notifier.notify_assessments(ranked)
            except Exception as exc:
                self._notifier_failed(notifier, "assessments", exc)

        try:
            self.store.prune(self.bounds.lookback_start)
            self.store.mark_seeded()
            self.store.save()
        except OSError as exc:
            self.last_poll_error = f"{type(exc).__name__}: {exc}"
            print(f"[poller] store error: {self.last_poll_error}", flush=True)
            return
        self.last_poll_error = None
        self._first_cycle = False
        self.ever_succeeded = True

    async def _assess(self, now: datetime, cold: bool):
        cfg = self.cfg
        store = self.store
        client = self.client
        now_iso = now.isoformat()
        region = {"place_id": cfg.place_id}
        bounds = window_bounds(now.date(), cfg.discovery)
        self.bounds = bounds
        lookback_iso = bounds.lookback_start.isoformat()

        # Stage 1: introduced species seen recently in the region.
        candidates = await client.fetch_introduced_species_counts(
            region, bounds.current_start.isoformat()
        )

        # Stage 2: refresh stale / missing all-time baselines.
        max_age = timedelta(hours=cfg.discovery.baseline_refresh_hours)
        stale: List[int] = []
        for c in candidates:
            b = store.get_baseline(c.taxon_id)
            if b is None or now - datetime.fromisoformat(b["fetched_at"]) > max_age:
                stale.append(c.taxon_id)
        if stale:
            counts = await client.fetch_counts_for_taxa(region, stale)
            for tid, n in counts.items():
                # 0 means "unknown" (the API may list the taxon under its
                # descendants); leave the baseline unset so classify drops it.
                if n >= 1:
                    store.set_baseline(tid, n, now_iso)
        all_time: Dict[int, int] = {
            c.taxon_id: store.get_baseline(c.taxon_id)["all_time_count"]
            for c in candidates
            if store.get_baseline(c.taxon_id) is not None
        }

        # Stage 3: classify onto threat / new tracks.
        classified = classify(
            candidates, all_time, self.threats, store.new_track, cfg.discovery
        )
        track_by_taxon = {c.candidate.taxon_id: c.track for c in classified}

        # Stage 3b: new-track taxa get fresh all-time and lookback counts.
        new_ids = [c.candidate.taxon_id for c in classified if c.track == "new"]
        if new_ids:
            fresh_all = await client.fetch_counts_for_taxa(region, new_ids)
            fresh_look = await client.fetch_counts_for_taxa(
                region, new_ids, d1=lookback_iso
            )
            for tid in new_ids:
                if fresh_all[tid] >= 1:  # 0 = unknown, keep the earlier baseline
                    store.set_baseline(tid, fresh_all[tid], now_iso, fresh_look[tid])
                    all_time[tid] = fresh_all[tid]

        # Stage 5 (run before stage 4 so no API call can fail after
        # store.add has persisted records whose sightings are not yet streamed).
        current_total = await client.fetch_total_observations(
            region, bounds.current_start.isoformat(), bounds.today.isoformat()
        )
        prior_total = await client.fetch_total_observations(
            region,
            bounds.prior_start.isoformat(),
            (bounds.current_start - timedelta(days=1)).isoformat(),
        )
        effort = effort_ratio(current_total, prior_total)

        # Stage 4: observations for every tracked taxon.
        tracked = [c.candidate.taxon_id for c in classified]
        sightings: List[Threat] = []
        if tracked:
            threats, records = await client.fetch_observations_for_taxa(
                region, tracked, lookback_iso
            )
            threat_by_id = {t.observation_id: t for t in threats}
            for rec in store.add(records):
                t = threat_by_id.get(rec.observation_id)
                if t is not None:
                    t.track = track_by_taxon.get(rec.taxon_id, "")
                    if not cold:
                        sightings.append(t)

        # Stage 6: cells and spread metrics.
        metrics = {}
        for tid in tracked:
            recs = store.records_for_taxon(tid)
            # A threat taxon tracked for the first time (e.g. just added to the
            # threat list) is an established species, not an arrival: seed it.
            first_threat = (
                track_by_taxon[tid] == "threat" and not store.get_cell_history(tid)
            )
            store.record_cells(
                tid, cells_by_first_seen(recs, cfg.spread.cell_km),
                seeded=cold or first_threat,
            )
            metrics[tid] = spread_metrics(
                recs, store.get_cell_history(tid), bounds, effort,
                cfg.spread, cfg.alert_rules,
            )

        # Stage 7: new-track bookkeeping, decisions, ranking.
        store.new_track = update_new_track(
            store.new_track, classified,
            {tid: m.shows_spread for tid, m in metrics.items()},
            all_time, now, cfg.discovery,
        )
        assessments = []
        cells_by_taxon: Dict[int, Set[str]] = {}
        for c in classified:
            tid = c.candidate.taxon_id
            baseline = store.get_baseline(tid) or {}
            assessments.append(decide(
                c, metrics[tid], all_time[tid], baseline.get("lookback_count"),
                cfg.area_name, now_iso, cfg.spread,
            ))
            cells_by_taxon[tid] = set(metrics[tid].cells_current)
        return rank(assessments), cells_by_taxon, sightings

    # ---- notification fan-out --------------------------------------------
    def _notifier_failed(self, notifier, what: str, exc: Exception) -> None:
        print(
            f"[poller] notifier {type(notifier).__name__} {what} failed: {exc}",
            flush=True,
        )

    async def _stream_sighting(self, t: Threat) -> None:
        self.total_sightings += 1
        self.recent_sightings.append(t.to_dict())
        self.recent_sightings = self.recent_sightings[-50:]
        for notifier in self.notifiers:
            try:
                await notifier.notify_sighting(t)
            except Exception as exc:
                self._notifier_failed(notifier, "sighting", exc)

    async def _dispatch_alert(self, a: SpeciesAssessment) -> None:
        self.total_alerts += 1
        self.recent_alerts.append(a.to_dict())
        self.recent_alerts = self.recent_alerts[-50:]
        for notifier in self.notifiers:
            try:
                await notifier.notify_alert(a)
            except Exception as exc:
                self._notifier_failed(notifier, "alert", exc)
