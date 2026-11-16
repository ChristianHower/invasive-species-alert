from __future__ import annotations

from datetime import date
from typing import Callable, List

from app.discovery import record_date
from app.geo import within_radius_miles
from app.models import SpeciesAssessment
from app.state import ObservationRecord


def filter_near(
    assessments: List[SpeciesAssessment],
    records_by_taxon: Callable[[int], List[ObservationRecord]],
    center_lat: float,
    center_lng: float,
    radius_mi: float,
    current_start: date,
) -> List[dict]:
    """Keep taxa with current-window sightings within the radius, in input order."""
    out: List[dict] = []
    for a in assessments:
        count = 0
        for r in records_by_taxon(a.taxon_id):
            if r.latitude is None or r.longitude is None:
                continue
            d = record_date(r)
            if d is None or d < current_start:
                continue
            if within_radius_miles(center_lat, center_lng, r.latitude, r.longitude, radius_mi):
                count += 1
        if count:
            item = a.to_dict()
            item["nearby_count"] = count
            out.append(item)
    return out
