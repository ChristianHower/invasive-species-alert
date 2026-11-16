from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Sequence

import yaml

from app.config import Taxon

LEGACY_SOURCE = "config.yaml taxa (deprecated)"


@dataclass
class ThreatEntry:
    id: int
    name: str
    source: str = ""


class ThreatIndex:
    def __init__(self, entries: List[ThreatEntry]):
        self.entries = list(entries)
        self._by_id: Dict[int, ThreatEntry] = {e.id: e for e in self.entries}

    def __len__(self) -> int:
        return len(self.entries)

    def match(self, taxon_id: int, ancestor_ids: Iterable[int]) -> Optional[ThreatEntry]:
        if taxon_id in self._by_id:
            return self._by_id[taxon_id]
        for aid in ancestor_ids:
            if aid in self._by_id:
                return self._by_id[aid]
        return None


def _warn(msg: str) -> str:
    print(f"[threats] WARNING {msg}")
    return msg


def load_threat_list(path: str, legacy: Sequence[Taxon] = ()) -> ThreatIndex:
    entries: List[ThreatEntry] = []
    seen = set()
    if os.path.exists(path):
        with open(path) as f:
            data = yaml.safe_load(f) or []
        for item in data:
            tid = int(item["id"])
            if tid in seen:
                continue
            seen.add(tid)
            entries.append(
                ThreatEntry(tid, str(item.get("name", "")), str(item.get("source", "")))
            )
    else:
        _warn(f"threat list not found: {path}")
    for t in legacy:
        if t.id not in seen:
            seen.add(t.id)
            entries.append(ThreatEntry(t.id, t.name, LEGACY_SOURCE))
    return ThreatIndex(entries)


async def validate_threat_list(
    index: ThreatIndex,
    fetch_taxon: Callable[[int], Awaitable[Optional[dict]]],
) -> List[str]:
    warnings: List[str] = []
    for e in index.entries:
        try:
            taxon = await fetch_taxon(e.id)
        except Exception as exc:  # validation never raises
            warnings.append(_warn(f"could not validate taxon {e.id} ({e.name}): {exc}"))
            continue
        if not taxon:
            warnings.append(_warn(f"taxon {e.id} ({e.name}) not found on iNaturalist"))
            continue
        sci = str(taxon.get("name", ""))
        if not sci or sci.lower() not in e.name.lower():
            warnings.append(
                _warn(f"taxon {e.id} is '{sci}' on iNaturalist but listed as '{e.name}'")
            )
    return warnings
