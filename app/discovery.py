"""Introduced-species discovery: classification and new-track graduation (pure functions)."""
from __future__ import annotations

from dataclasses import dataclass
import math
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Set

from app.clustering import cell_key, cluster_records
from app.config import AlertRules, Discovery, Spread
from app.inaturalist import SpeciesCount
from app.state import ObservationRecord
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


@dataclass
class WindowBounds:
    today: date
    current_start: date
    prior_start: date
    lookback_start: date


def window_bounds(today: date, rules: Discovery) -> WindowBounds:
    current_start = today - timedelta(days=rules.recent_window_days)
    return WindowBounds(
        today=today,
        current_start=current_start,
        prior_start=current_start - timedelta(days=rules.recent_window_days),
        lookback_start=today - timedelta(days=rules.spread_lookback_days),
    )


def record_date(r: ObservationRecord) -> Optional[date]:
    for raw in (r.observed_on, (r.created_at or "")[:10]):
        if raw:
            try:
                return date.fromisoformat(raw[:10])
            except ValueError:
                continue
    return None


def cells_by_first_seen(records: List[ObservationRecord], cell_km: float) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for r in records:
        d = record_date(r)
        if r.latitude is None or r.longitude is None or d is None:
            continue
        key = cell_key(r.latitude, r.longitude, cell_km)
        iso = d.isoformat()
        if key not in out or iso < out[key]:
            out[key] = iso
    return out


def effort_ratio(current_total: int, prior_total: int) -> float:
    return current_total / max(prior_total, 1)


@dataclass
class SpreadMetrics:
    cells_current: Set[str]
    new_cells: Set[str]
    observers_current: int
    observers_prior: int
    observer_growth: float
    has_cluster: bool
    spread_score: float
    recent_count: int
    confirmed_count: int
    unconfirmed_count: int
    center_lat: Optional[float]
    center_lng: Optional[float]
    latest_observation_id: Optional[int]

    @property
    def shows_spread(self) -> bool:
        return bool(self.new_cells) or self.has_cluster or self.observer_growth > 1.0


def spread_metrics(
    records: List[ObservationRecord],
    cell_history: Dict[str, dict],
    bounds: WindowBounds,
    effort: float,
    spread: Spread,
    alert_rules: AlertRules,
) -> SpreadMetrics:
    current: List[ObservationRecord] = []
    prior: List[ObservationRecord] = []
    for r in records:
        d = record_date(r)
        if d is None:
            continue
        if d >= bounds.current_start:
            current.append(r)
        elif bounds.prior_start <= d < bounds.current_start:
            prior.append(r)

    geo = [r for r in current if r.latitude is not None and r.longitude is not None]
    cells_current = {cell_key(r.latitude, r.longitude, spread.cell_km) for r in geo}
    start_iso = bounds.current_start.isoformat()
    new_cells = set()
    for c in cells_current:
        h = cell_history.get(c)
        if h and not h.get("seeded") and h.get("first_seen", "") >= start_iso:
            new_cells.add(c)

    obs_cur = len({r.user_id for r in current if r.user_id})
    obs_prior = len({r.user_id for r in prior if r.user_id})
    growth = (obs_cur / max(obs_prior, 1)) / max(effort, 0.1)

    has_cluster = bool(
        cluster_records(
            current,
            radius_km=alert_rules.cluster_radius_km,
            min_occurrences=alert_rules.min_occurrences,
            window_days=alert_rules.window_days,
            taxon_name_fn=lambda _t: "",
        )
    )
    score = (
        spread.weight_new_cells * len(new_cells)
        + spread.weight_observer_growth * (math.log2(growth) if growth > 1 else 0.0)
        + spread.weight_cluster * (1 if has_cluster else 0)
    )
    confirmed = sum(1 for r in current if r.quality_grade == "research")
    return SpreadMetrics(
        cells_current=cells_current,
        new_cells=new_cells,
        observers_current=obs_cur,
        observers_prior=obs_prior,
        observer_growth=growth,
        has_cluster=has_cluster,
        spread_score=score,
        recent_count=len(current),
        confirmed_count=confirmed,
        unconfirmed_count=len(current) - confirmed,
        center_lat=sum(r.latitude for r in geo) / len(geo) if geo else None,
        center_lng=sum(r.longitude for r in geo) / len(geo) if geo else None,
        latest_observation_id=max((r.observation_id for r in current), default=None),
    )
