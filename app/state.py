"""Persistent rolling window of observations + alert cooldown bookkeeping.

For spatial clustering we can't just remember a set of IDs — we need to keep
each observation's coordinates and timestamp for the length of the alert
window, and prune anything older. This replaces the old seen-ID-only store.

Backed by a JSON file so a restart doesn't lose the window or re-alert.
Not concurrency-hardened: only the single poller task writes to it.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

_DEFAULT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "observation_store.json",
)


@dataclass
class ObservationRecord:
    observation_id: int
    taxon_id: int
    observed_species: str
    place_guess: str
    latitude: Optional[float]
    longitude: Optional[float]
    observed_on: str          # YYYY-MM-DD (may be "")
    created_at: str           # ISO timestamp from iNaturalist
    window_ts: str            # ISO timestamp we use for window pruning

    def to_dict(self) -> dict:
        return asdict(self)


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        # Python 3.9 fromisoformat doesn't accept 'Z'; normalize it.
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


class ObservationStore:
    def __init__(self, path: str | None = None, window_days: int = 7) -> None:
        self.path = path or os.environ.get("SEEN_STORE_PATH") or _DEFAULT_PATH
        self.window_days = window_days
        self._records: Dict[int, ObservationRecord] = {}
        self._cooldowns: Dict[str, str] = {}  # cooldown_key -> ISO expiry
        self._load()

    # ---- persistence ------------------------------------------------------
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (json.JSONDecodeError, OSError):
            return
        for raw in data.get("records", []):
            try:
                rec = ObservationRecord(**raw)
                self._records[rec.observation_id] = rec
            except TypeError:
                continue
        self._cooldowns = dict(data.get("cooldowns", {}))
        self.prune()

    def _save(self) -> None:
        tmp = f"{self.path}.tmp"
        payload = {
            "records": [r.to_dict() for r in self._records.values()],
            "cooldowns": self._cooldowns,
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, self.path)

    # ---- window management ------------------------------------------------
    def prune(self) -> None:
        """Drop records older than the window and expired cooldowns."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.window_days)
        keep: Dict[int, ObservationRecord] = {}
        for oid, rec in self._records.items():
            ts = _parse_iso(rec.window_ts) or _parse_iso(rec.created_at)
            if ts is None or ts >= cutoff:
                keep[oid] = rec
        self._records = keep

        now = datetime.now(timezone.utc)
        self._cooldowns = {
            k: v
            for k, v in self._cooldowns.items()
            if (_parse_iso(v) or now) > now
        }

    # ---- observations -----------------------------------------------------
    def is_seen(self, observation_id: int) -> bool:
        return observation_id in self._records

    def add(self, records: Iterable[ObservationRecord]) -> int:
        """Add new records (ignores ones already present). Returns #added."""
        added = 0
        for rec in records:
            if rec.observation_id not in self._records:
                self._records[rec.observation_id] = rec
                added += 1
        if added:
            self._save()
        return added

    def records_in_window(self) -> List[ObservationRecord]:
        self.prune()
        return list(self._records.values())

    # ---- cooldowns --------------------------------------------------------
    def in_cooldown(self, key: str) -> bool:
        exp = _parse_iso(self._cooldowns.get(key, ""))
        return exp is not None and exp > datetime.now(timezone.utc)

    def set_cooldown(self, key: str, hours: float) -> None:
        expiry = datetime.now(timezone.utc) + timedelta(hours=hours)
        self._cooldowns[key] = expiry.isoformat()
        self._save()

    def __len__(self) -> int:
        return len(self._records)
