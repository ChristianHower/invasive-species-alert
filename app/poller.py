"""Background polling loop.

Each cycle:
  1. Fetch recent observations (within the alert window) from iNaturalist.
  2. Add genuinely new ones to the rolling window store and stream them to
     the page as low-key "sighting" events (activity feed).
  3. Run spatial clustering over everything in the window.
  4. For each cluster that crosses the threshold and is not in cooldown,
     fire a loud "cluster" ALERT and start its cooldown.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import List

from .clustering import cluster_cooldown_key, find_clusters
from .config import Config
from .inaturalist import fetch_recent_observations
from .models import ClusterAlert, Threat
from .notifiers import Notifier
from .state import ObservationStore


class Poller:
    def __init__(
        self,
        cfg: Config,
        store: ObservationStore,
        notifiers: List[Notifier],
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.notifiers = notifiers
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

        # Lightweight status, surfaced on the web page for reassurance.
        self.last_poll_at: str | None = None
        self.last_poll_error: str | None = None
        self.total_alerts: int = 0          # cluster alerts fired
        self.total_sightings: int = 0       # individual sightings streamed
        self.recent_sightings: List[dict] = []
        self.recent_clusters: List[dict] = []

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="inat-poller")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
            self._task = None

    async def _run(self) -> None:
        # On first run, seed the window WITHOUT streaming the whole backlog as
        # new sightings. Clustering still runs so a pre-existing hotspot can
        # alert immediately on startup.
        first_run = len(self.store) == 0
        while not self._stop.is_set():
            await self._poll_once(stream_sightings=not first_run)
            first_run = False
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.cfg.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass  # normal: interval elapsed, poll again

    async def _poll_once(self, stream_sightings: bool) -> None:
        self.last_poll_at = datetime.now(timezone.utc).isoformat()
        try:
            threats, records = await fetch_recent_observations(self.cfg)
            self.last_poll_error = None
        except Exception as exc:  # network / API hiccup shouldn't kill the loop
            self.last_poll_error = f"{type(exc).__name__}: {exc}"
            print(f"[poller] fetch error: {self.last_poll_error}", flush=True)
            return

        # Which observations are new (not already in the window store)?
        new_threats = [t for t in threats if not self.store.is_seen(t.observation_id)]
        new_threats.reverse()  # oldest-first for chronological streaming

        added = self.store.add(records)

        if stream_sightings:
            for threat in new_threats:
                await self._stream_sighting(threat)
        else:
            print(
                f"[poller] seeded {added} observations into the "
                f"{self.cfg.alert_rules.window_days}-day window "
                f"(no sighting spam on first run)",
                flush=True,
            )

        # Clustering runs every poll, including the seeding run.
        await self._detect_and_alert()

    async def _stream_sighting(self, threat: Threat) -> None:
        self.total_sightings += 1
        self.recent_sightings.append(threat.to_dict())
        self.recent_sightings = self.recent_sightings[-50:]
        for notifier in self.notifiers:
            try:
                await notifier.notify_sighting(threat)
            except Exception as exc:
                print(
                    f"[poller] notifier {type(notifier).__name__} "
                    f"sighting failed: {exc}",
                    flush=True,
                )

    async def _detect_and_alert(self) -> None:
        records = self.store.records_in_window()
        clusters = find_clusters(
            records, self.cfg.alert_rules, self.cfg.taxon_name
        )
        for cluster in clusters:
            key = cluster_cooldown_key(cluster, self.cfg.alert_rules.cluster_radius_km)
            if self.store.in_cooldown(key):
                continue
            self.store.set_cooldown(key, self.cfg.alert_rules.cooldown_hours)
            await self._dispatch_cluster(cluster)

    async def _dispatch_cluster(self, cluster: ClusterAlert) -> None:
        self.total_alerts += 1
        self.recent_clusters.append(cluster.to_dict())
        self.recent_clusters = self.recent_clusters[-50:]
        for notifier in self.notifiers:
            try:
                await notifier.notify_cluster(cluster)
            except Exception as exc:
                print(
                    f"[poller] notifier {type(notifier).__name__} "
                    f"cluster failed: {exc}",
                    flush=True,
                )
