"""User triage of ranked species: star (keep an eye on) or dismiss (irrelevant).

Kept in its own small JSON file, separate from ``observation_store.json``, so a
cold re-seed of the observation store never wipes the user's choices. Keyed by
iNaturalist taxon id. A taxon with no entry is untriaged.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Dict, Optional

STATUSES = ("starred", "dismissed")

_DEFAULT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "triage.json",
)


class TriageStore:
    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or os.environ.get("TRIAGE_STORE_PATH") or _DEFAULT_PATH
        self._items: Dict[int, dict] = {}
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"[triage] cannot read {self.path} ({exc}); starting empty", flush=True)
            return
        for k, v in (raw or {}).items():
            try:
                tid = int(k)
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict) and v.get("status") in STATUSES:
                self._items[tid] = v

    def _save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({str(k): v for k, v in self._items.items()}, fh, indent=1)
        os.replace(tmp, self.path)

    def get(self, taxon_id: int) -> str:
        """Return "starred", "dismissed" or "" for an untriaged taxon."""
        entry = self._items.get(int(taxon_id))
        return entry["status"] if entry else ""

    def set(self, taxon_id: int, status: str) -> str:
        """Set a taxon's status; "" (or "none") clears it. Returns the new status."""
        status = (status or "").strip().lower()
        if status == "none":
            status = ""
        if status and status not in STATUSES:
            raise ValueError(f"unknown triage status: {status!r}")
        tid = int(taxon_id)
        if status:
            self._items[tid] = {
                "status": status,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        else:
            self._items.pop(tid, None)
        self._save()
        return status

    def all(self) -> Dict[int, str]:
        return {k: v["status"] for k, v in self._items.items()}
