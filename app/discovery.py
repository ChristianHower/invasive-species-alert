"""Introduced-species discovery: classification and new-track graduation (pure functions)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.config import Discovery
from app.inaturalist import SpeciesCount
from app.threats import ThreatEntry, ThreatIndex

ALLOWED_RANKS = {"species", "subspecies", "variety", "form", "hybrid", "complex"}


@dataclass
class Classified:
    candidate: SpeciesCount
    track: str  # "threat" or "new"
    threat: Optional[ThreatEntry]


def classify(
    candidates: List[SpeciesCount],
    all_time_counts: Dict[int, int],
    threats: ThreatIndex,
    new_track: Dict[int, dict],
    rules: Discovery,
) -> List[Classified]:
    out: List[Classified] = []
    for c in candidates:
        if c.rank not in ALLOWED_RANKS:
            continue
        if c.taxon_id not in all_time_counts:
            continue
        entry = threats.match(c.taxon_id, c.ancestor_ids)
        if entry is not None:
            out.append(Classified(c, "threat", entry))
        elif (
            all_time_counts[c.taxon_id] <= rules.novelty_max_records
            or c.taxon_id in new_track
        ):
            out.append(Classified(c, "new", None))
    return out


def update_new_track(
    new_track: Dict[int, dict],
    classified: List[Classified],
    spread_by_taxon: Dict[int, bool],
    all_time_counts: Dict[int, int],
    now: datetime,
    rules: Discovery,
) -> Dict[int, dict]:
    now_iso = now.isoformat()
    result = {tid: dict(e) for tid, e in new_track.items()}
    threat_ids = set()
    for c in classified:
        tid = c.candidate.taxon_id
        if c.track == "threat":
            threat_ids.add(tid)
        elif tid not in result:
            result[tid] = {"since": now_iso, "last_spread_at": now_iso}
    for tid, spread in spread_by_taxon.items():
        if spread and tid in result:
            result[tid]["last_spread_at"] = now_iso
    quiet = timedelta(days=rules.graduation_quiet_days)
    return {
        tid: e
        for tid, e in result.items()
        if tid not in threat_ids
        and now - datetime.fromisoformat(e["last_spread_at"]) <= quiet
    }
