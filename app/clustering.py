"""Spatial clustering of recent observations ("Option B" alerting).

Given the observations currently inside the rolling time window, find groups
of >= min_occurrences sightings of the SAME species that all fit within
cluster_radius_km of each other. Each such group becomes a ClusterAlert.

The algorithm is deliberately simple (greedy, O(n^2) per species) because the
number of observations in a single bbox + window is small (hundreds at most).
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Dict, List

from .config import AlertRules
from .models import ClusterAlert
from .state import ObservationRecord


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two points, in kilometers."""
    r = 6371.0088  # mean Earth radius (km)
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


def cell_key(lat: float, lng: float, cell_km: float) -> str:
    """Snap a point to a square grid cell of roughly ``cell_km`` and name it."""
    # ~111 km per degree of latitude; size the cell to cell_km.
    cell_deg = max(cell_km / 111.0, 0.01)
    return f"{round(lat / cell_deg)}:{round(lng / cell_deg)}"


def _cluster_key(taxon_id: int, lat: float, lng: float, radius_km: float) -> str:
    """Coarse grid-cell key for cooldown bookkeeping (species + area)."""
    return f"{taxon_id}:{cell_key(lat, lng, radius_km)}"


def find_clusters(
    records: List[ObservationRecord],
    rules: AlertRules,
    taxon_name_fn,
) -> List[ClusterAlert]:
    """Return one ClusterAlert per detected cluster (deduplicated by members).

    A record qualifies as a cluster center if at least `min_occurrences`
    records of the same taxon (including itself) lie within `cluster_radius_km`.
    We pick the center with the most neighbors first, claim its members, and
    continue so a single sighting isn't counted into two overlapping clusters.
    """
    return cluster_records(
        records,
        radius_km=rules.cluster_radius_km,
        min_occurrences=rules.min_occurrences,
        window_days=rules.window_days,
        taxon_name_fn=taxon_name_fn,
    )


def cluster_records(
    records: List[ObservationRecord],
    *,
    radius_km: float,
    min_occurrences: int,
    window_days: int,
    taxon_name_fn,
) -> List[ClusterAlert]:
    """Greedy spatial clustering with explicit parameters.

    This is the engine behind both the background poller (via
    :func:`find_clusters`, which passes the configured ``AlertRules``) and the
    on-demand ``/api/results`` endpoint, where the user's chosen radius drives
    ``radius_km``. ``window_days`` is carried onto each alert for display only;
    callers are responsible for supplying records already inside the window.
    """
    by_taxon: Dict[int, List[ObservationRecord]] = {}
    for rec in records:
        if rec.latitude is None or rec.longitude is None:
            continue
        by_taxon.setdefault(rec.taxon_id, []).append(rec)

    alerts: List[ClusterAlert] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for taxon_id, recs in by_taxon.items():
        claimed: set[int] = set()

        # Precompute neighbor lists.
        while True:
            best_center = None
            best_members: List[ObservationRecord] = []

            for center in recs:
                if center.observation_id in claimed:
                    continue
                members = [
                    r
                    for r in recs
                    if r.observation_id not in claimed
                    and haversine_km(
                        center.latitude, center.longitude,
                        r.latitude, r.longitude,
                    )
                    <= radius_km
                ]
                if len(members) > len(best_members):
                    best_center, best_members = center, members

            if best_center is None or len(best_members) < min_occurrences:
                break  # no remaining group meets the threshold

            for m in best_members:
                claimed.add(m.observation_id)

            alerts.append(
                _build_alert(
                    taxon_id, best_members, radius_km, window_days,
                    taxon_name_fn, now_iso,
                )
            )

    return alerts


def _build_alert(
    taxon_id: int,
    members: List[ObservationRecord],
    radius_km: float,
    window_days: int,
    taxon_name_fn,
    now_iso: str,
) -> ClusterAlert:
    lat = sum(m.latitude for m in members) / len(members)
    lng = sum(m.longitude for m in members) / len(members)

    observed_dates = sorted(m.observed_on for m in members if m.observed_on)
    species = next(
        (m.observed_species for m in members if m.observed_species), "Unknown species"
    )
    place = next((m.place_guess for m in members if m.place_guess), "")

    return ClusterAlert(
        taxon_id=taxon_id,
        taxon_name=taxon_name_fn(taxon_id),
        observed_species=species,
        count=len(members),
        window_days=window_days,
        radius_km=radius_km,
        center_lat=lat,
        center_lng=lng,
        place_guess=place,
        first_observed=observed_dates[0] if observed_dates else "",
        last_observed=observed_dates[-1] if observed_dates else "",
        observation_ids=[m.observation_id for m in members],
        observation_urls=[
            f"https://www.inaturalist.org/observations/{m.observation_id}"
            for m in members
        ],
        detected_at=now_iso,
        observations=[
            {
                "observation_id": m.observation_id,
                "url": f"https://www.inaturalist.org/observations/{m.observation_id}",
                "observed_on": m.observed_on or (m.created_at or "")[:10],
                "place_guess": m.place_guess,
                "quality_grade": m.quality_grade,
            }
            for m in sorted(
                members,
                key=lambda m: (m.observed_on or (m.created_at or "")[:10], m.observation_id),
                reverse=True,
            )
        ],
    )


def cluster_cooldown_key(alert: ClusterAlert, radius_km: float) -> str:
    return _cluster_key(alert.taxon_id, alert.center_lat, alert.center_lng, radius_km)
