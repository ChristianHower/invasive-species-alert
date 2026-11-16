"""Introduced-species discovery: classification and new-track graduation (pure functions)."""
from __future__ import annotations

from dataclasses import dataclass
import math
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Set

from app.clustering import cell_key, cluster_records
from app.config import AlertRules, Discovery, Spread
from app.inaturalist import SpeciesCount
from app.models import SpeciesAssessment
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
    if obs_cur >= spread.min_observers_for_growth and obs_cur > obs_prior:
        growth = (obs_cur / max(obs_prior, 1)) / max(effort, 0.1)
    else:
        growth = 1.0  # too few observers, or no increase: not a growth signal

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


def _reason(m: SpreadMetrics, first_arrival: bool, area_name: str) -> str:
    parts: List[str] = []
    if first_arrival:
        parts.append(f"first record in {area_name}")
    n = len(m.new_cells)
    if n >= 1:
        parts.append(f"spread into {n} new area" + ("" if n == 1 else "s"))
    if m.observer_growth > 1:
        parts.append(f"observers up {m.observer_growth:.1f}x")
    if m.has_cluster:
        parts.append("clustered sightings")
    if not parts:
        reason = "No recent spread"
    else:
        text = "; ".join(parts)
        reason = text[0].upper() + text[1:]
    if m.confirmed_count == 0 and m.recent_count > 0:
        reason += " (UNCONFIRMED ID)"
    return reason


def decide(
    c: Classified,
    m: SpreadMetrics,
    all_time_count: int,
    lookback_count: Optional[int],
    area_name: str,
    now_iso: str,
    spread: Spread,
) -> SpeciesAssessment:
    first_arrival = (
        c.track == "new"
        and lookback_count is not None
        and all_time_count >= 1
        and all_time_count <= lookback_count
    )
    is_alert = first_arrival or m.spread_score >= spread.alert_threshold
    cand = c.candidate
    return SpeciesAssessment(
        taxon_id=cand.taxon_id,
        scientific_name=cand.scientific_name,
        common_name=cand.common_name,
        track=c.track,
        priority="ALERT" if is_alert else "WATCH",
        reason=_reason(m, first_arrival, area_name),
        recent_count=m.recent_count,
        all_time_count=all_time_count,
        new_cells=len(m.new_cells),
        cells_current=len(m.cells_current),
        observers_current=m.observers_current,
        observers_prior=m.observers_prior,
        observer_growth=m.observer_growth,
        has_cluster=m.has_cluster,
        spread_score=m.spread_score,
        confirmed_count=m.confirmed_count,
        unconfirmed_count=m.unconfirmed_count,
        threat_source=c.threat.source if c.threat else "",
        latest_observation_url=(
            f"https://www.inaturalist.org/observations/{m.latest_observation_id}"
            if m.latest_observation_id is not None else ""
        ),
        center_lat=m.center_lat,
        center_lng=m.center_lng,
        assessed_at=now_iso,
    )


def rank(assessments: List[SpeciesAssessment]) -> List[SpeciesAssessment]:
    return sorted(
        assessments,
        key=lambda a: (a.priority != "ALERT", -a.spread_score, -a.recent_count),
    )


def should_alert(
    a: SpeciesAssessment,
    cells_current: Set[str],
    last_alert: Optional[dict],
    now: datetime,
    cooldown_hours: float,
) -> bool:
    if a.priority != "ALERT":
        return False
    if last_alert is None:
        return True
    if cells_current - set(last_alert["cells"]):
        return True
    at = datetime.fromisoformat(last_alert["at"].replace("Z", "+00:00"))
    if now - at >= timedelta(hours=cooldown_hours) and a.spread_score > last_alert["score"]:
        return True
    return False
