"""Persistent record of which observations we have already alerted on.

Kept dead simple for the MVP: an in-memory set backed by a JSON file so a
restart does not re-alert on everything. Not concurrency-hardened because
only the single poller task writes to it.
"""
from __future__ import annotations

import json
import os
from typing import Iterable, Set

_DEFAULT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "seen_observations.json",
)


class SeenStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.environ.get("SEEN_STORE_PATH") or _DEFAULT_PATH
        self._seen: Set[int] = set()
        self._load()

    def _load(self) -> None:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    self._seen = set(int(x) for x in json.load(fh))
            except (json.JSONDecodeError, ValueError, OSError):
                # Corrupt / unreadable state should not crash startup.
                self._seen = set()

    def _save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sorted(self._seen), fh)
        os.replace(tmp, self.path)

    def is_seen(self, observation_id: int) -> bool:
        return observation_id in self._seen

    def mark_seen(self, observation_ids: Iterable[int]) -> None:
        before = len(self._seen)
        self._seen.update(int(i) for i in observation_ids)
        if len(self._seen) != before:
            self._save()

    def __len__(self) -> int:
        return len(self._seen)
