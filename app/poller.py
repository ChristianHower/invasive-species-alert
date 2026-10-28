"""Background polling loop.

Periodically queries iNaturalist, filters out observations we have already
seen, and pushes genuinely new ones to all configured notifiers.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import List

from .config import Config
from .inaturalist import fetch_recent_observations
from .models import Threat
from .notifiers import Notifier
from .state import SeenStore


class Poller:
    def __init__(
        self,
        cfg: Config,
        store: SeenStore,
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
        self.total_alerts: int = 0
        self.recent: List[dict] = []  # last N threats for page bootstrap

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="inat-poller")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
            self._task = None

    async def _run(self) -> None:
        # On first run, seed the "seen" set WITHOUT alerting, so we don't
        # dump the entire backlog of existing observations as "new".
        first_run = len(self.store) == 0
        while not self._stop.is_set():
            await self._poll_once(alert=not first_run)
            first_run = False
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.cfg.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass  # normal: interval elapsed, poll again

    async def _poll_once(self, alert: bool) -> None:
        self.last_poll_at = datetime.now(timezone.utc).isoformat()
        try:
            observations = await fetch_recent_observations(self.cfg)
            self.last_poll_error = None
        except Exception as exc:  # network / API hiccup shouldn't kill the loop
            self.last_poll_error = f"{type(exc).__name__}: {exc}"
            print(f"[poller] fetch error: {self.last_poll_error}", flush=True)
            return

        new_threats = [
            obs for obs in observations if not self.store.is_seen(obs.observation_id)
        ]
        # Oldest-first so alerts arrive in chronological order.
        new_threats.reverse()

        if new_threats:
            self.store.mark_seen(t.observation_id for t in new_threats)

        if alert:
            for threat in new_threats:
                await self._dispatch(threat)
        else:
            # Seeding run: record as seen but stay quiet.
            print(
                f"[poller] seeded {len(new_threats)} existing observations "
                f"(no alerts on first run)",
                flush=True,
            )

    async def _dispatch(self, threat: Threat) -> None:
        self.total_alerts += 1
        self.recent.append(threat.to_dict())
        self.recent = self.recent[-50:]
        for notifier in self.notifiers:
            try:
                await notifier.notify(threat)
            except Exception as exc:
                print(
                    f"[poller] notifier {type(notifier).__name__} failed: {exc}",
                    flush=True,
                )
