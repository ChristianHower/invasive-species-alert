"""Persistent observation store plus spread-history bookkeeping.

Keeps recent observations (for the spread lookback), per-taxon all-time
baselines, a never-pruned grid-cell history, last-alert records and the
"new species" tracking table. Backed by a JSON file so restarts don't lose
history or re-alert. Only the single poller task writes to it; mutators other
than ``add`` do not save, the poller calls ``save()`` once per cycle.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from datetime import date, datetime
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
    window_ts: str            # ISO timestamp we use for pruning
    user_id: int = 0
    quality_grade: str = ""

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


def _int_keyed(raw) -> dict:
    out = {}
    for k, v in (raw or {}).items():
        try:
            out[int(k)] = v
        except (TypeError, ValueError):
            continue
    return out


def _record_date(rec: "ObservationRecord") -> Optional[date]:
    # Same rule as discovery.record_date (copied to avoid a circular import).
    for raw in (rec.observed_on, (rec.created_at or "")[:10]):
        if raw:
            try:
                return date.fromisoformat(raw[:10])
            except ValueError:
                continue
    return None


class ObservationStore:
    def __init__(
        self,
        path: Optional[str] = None,
        retention_days: int = 56,
        place_id: Optional[int] = None,
    ) -> None:
        self.path = path or os.environ.get("SEEN_STORE_PATH") or _DEFAULT_PATH
        self.retention_days = retention_days
        self.place_id = place_id
        # Cold until a file marked "seeded_complete" for this place is loaded.
        self.is_new_store: bool = True
        self._seeded: bool = False
        self._records: Dict[int, ObservationRecord] = {}
        self._baselines: Dict[int, dict] = {}
        self._cell_history: Dict[int, Dict[str, dict]] = {}
        self._alerts: Dict[int, dict] = {}
        self._new_track: Dict[int, dict] = {}
        self._load()

    # ---- persistence ------------------------------------------------------
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (ValueError, OSError) as exc:
            print(f"[store] cannot read {self.path} ({exc}); starting cold", flush=True)
            return
        if not isinstance(data, dict):
            return
        if not data.get("seeded_complete"):
            # Pre-discovery store, or a cold cycle that never finished:
            # discard everything and reseed from scratch.
            return
        if self.place_id is not None and data.get("place_id") != self.place_id:
            print("[store] store is for a different place; starting cold", flush=True)
            return
        for raw in data.get("records", []):
            try:
                rec = ObservationRecord(**raw)
                self._records[rec.observation_id] = rec
            except TypeError:
                continue
        self._baselines = _int_keyed(data.get("baselines"))
        self._cell_history = _int_keyed(data.get("cell_history"))
        self._alerts = _int_keyed(data.get("alerts"))
        self._new_track = _int_keyed(data.get("new_track"))
        self._seeded = True
        self.is_new_store = False
        # No pruning here: the first cycle prunes against its window bounds.

    def mark_seeded(self) -> None:
        """Mark the store as fully seeded; the next save() persists it."""
        self._seeded = True

    def save(self) -> None:
        tmp = f"{self.path}.tmp"
        payload = {
            "seeded_complete": self._seeded,
            "place_id": self.place_id,
            "records": [r.to_dict() for r in self._records.values()],
            "baselines": {str(k): v for k, v in self._baselines.items()},
            "cell_history": {str(k): v for k, v in self._cell_history.items()},
            "alerts": {str(k): v for k, v in self._alerts.items()},
            "new_track": {str(k): v for k, v in self._new_track.items()},
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, self.path)

    # ---- window management ------------------------------------------------
    def prune(self, lookback_start: date) -> None:
        """Drop records dated before lookback_start. Never touches cell history."""
        keep: Dict[int, ObservationRecord] = {}
        for oid, rec in self._records.items():
            d = _record_date(rec)
            if d is None:
                ts = _parse_iso(rec.window_ts)
                d = ts.date() if ts is not None else None
            if d is None or d >= lookback_start:
                keep[oid] = rec
        self._records = keep

    # ---- observations -----------------------------------------------------
    def is_seen(self, observation_id: int) -> bool:
        return observation_id in self._records

    def add(self, records: Iterable[ObservationRecord]) -> List[ObservationRecord]:
        """Add records not already present; returns the newly added ones."""
        added: List[ObservationRecord] = []
        for rec in records:
            if rec.observation_id not in self._records:
                self._records[rec.observation_id] = rec
                added.append(rec)
        if added:
            self.save()
        return added

    def records_for_taxon(self, taxon_id: int) -> List[ObservationRecord]:
        return [r for r in self._records.values() if r.taxon_id == taxon_id]

    def all_records(self) -> List[ObservationRecord]:
        return list(self._records.values())

    # ---- baselines --------------------------------------------------------
    def get_baseline(self, taxon_id: int) -> Optional[dict]:
        return self._baselines.get(taxon_id)

    def set_baseline(
        self,
        taxon_id: int,
        all_time_count: int,
        fetched_at: str,
        lookback_count: Optional[int] = None,
    ) -> None:
        self._baselines[taxon_id] = {
            "all_time_count": all_time_count,
            "lookback_count": lookback_count,
            "fetched_at": fetched_at,
        }

    # ---- cell history -----------------------------------------------------
    def get_cell_history(self, taxon_id: int) -> Dict[str, dict]:
        return self._cell_history.get(taxon_id, {})

    def record_cells(
        self, taxon_id: int, cells: Dict[str, str], seeded: bool
    ) -> None:
        """Add cells (key -> first_seen date) not already in history."""
        hist = self._cell_history.setdefault(taxon_id, {})
        for key, first_seen in cells.items():
            if key not in hist:
                hist[key] = {"first_seen": first_seen, "seeded": seeded}

    # ---- alerts -----------------------------------------------------------
    def get_last_alert(self, taxon_id: int) -> Optional[dict]:
        return self._alerts.get(taxon_id)

    def set_last_alert(
        self, taxon_id: int, at: str, score: float, cells: List[str]
    ) -> None:
        self._alerts[taxon_id] = {"at": at, "score": score, "cells": list(cells)}

    # ---- new-species tracking --------------------------------------------
    @property
    def new_track(self) -> Dict[int, dict]:
        return self._new_track

    @new_track.setter
    def new_track(self, value: Dict[int, dict]) -> None:
        self._new_track = value

    def __len__(self) -> int:
        return len(self._records)
