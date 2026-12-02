"""US town lookup + distance helpers for the location setting.

Powers two things:
  1. The town autocomplete on the web page (type a town, pick it from a
     dropdown) via :func:`search_towns`.
  2. A 50-mile (configurable) radius filter, via :func:`haversine_km` /
     :func:`miles_to_km`. The page applies the radius client-side today; the
     same helpers are reused when the radius drives the server-side query
     later (see the staging note in ``inaturalist.py``).

Town data is a bundled, deduplicated snapshot of the GeoNames US postal-code
dataset (CC BY 4.0, https://www.geonames.org) — one entry per (city, state),
with lat/lng averaged across the city's ZIP codes. No API key, works offline.

The haversine here is intentionally a standalone copy (not imported from
``clustering.py``) so this module has no dependency on the clustering work.
"""
from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from typing import List, Optional, TypedDict

_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "us_cities.json")

MILES_PER_KM = 0.621371
KM_PER_MILE = 1.609344


class Town(TypedDict):
    city: str
    state: str
    lat: float
    lng: float


def miles_to_km(miles: float) -> float:
    return miles * KM_PER_MILE


def km_to_miles(km: float) -> float:
    return km * MILES_PER_KM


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


def within_radius_miles(
    center_lat: float, center_lng: float, lat: float, lng: float, radius_miles: float
) -> bool:
    """True if (lat, lng) is within ``radius_miles`` of the center."""
    return haversine_km(center_lat, center_lng, lat, lng) <= miles_to_km(radius_miles)


class BBox(TypedDict):
    swlat: float
    swlng: float
    nelat: float
    nelng: float


def bbox_around(center_lat: float, center_lng: float, radius_miles: float) -> BBox:
    """A lat/lng bounding box that fully contains the radius circle.

    Used to turn a town + radius into the ``swlat/swlng/nelat/nelng`` box the
    iNaturalist API expects. The box is a superset of the circle (it has
    corners the circle doesn't reach), so the server fetch is deliberately a
    little wider than the radius; the exact circular filter is applied
    afterwards with :func:`within_radius_miles`.
    """
    radius_km = miles_to_km(max(radius_miles, 0.0))
    # ~111 km per degree of latitude everywhere.
    dlat = radius_km / 111.0
    # Degrees of longitude per km shrink with latitude (cos scaling). Guard
    # against the poles where cos -> 0.
    cos_lat = max(math.cos(math.radians(center_lat)), 1e-6)
    dlng = radius_km / (111.320 * cos_lat)
    return BBox(
        swlat=center_lat - dlat,
        swlng=center_lng - dlng,
        nelat=center_lat + dlat,
        nelng=center_lng + dlng,
    )


@lru_cache(maxsize=1)
def _load_towns() -> List[Town]:
    with open(_DATA_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def all_towns() -> List[Town]:
    return _load_towns()


def search_towns(query: str, limit: int = 10, state: Optional[str] = None) -> List[Town]:
    """Return up to ``limit`` towns matching ``query`` for autocomplete.

    Matching rules, in priority order:
      1. "City, ST" — if the query contains a comma, match city prefix AND
         state (code or name fragment).
      2. Plain query — match towns whose city name starts with the query
         first (prefix), then towns that merely contain it.

    Results are deduplicated and capped at ``limit``. If ``state`` (a
    two-letter code) is given, only towns in that state are considered.
    """
    q = (query or "").strip().lower()
    if len(q) < 2:
        return []

    towns = _load_towns()
    if state:
        st = state.strip().lower()
        towns = [t for t in towns if t["state"].lower() == st]

    # "City, ST" style query.
    if "," in q:
        city_part, state_part = (p.strip() for p in q.split(",", 1))
        matches = [
            t
            for t in towns
            if t["city"].lower().startswith(city_part)
            and (
                t["state"].lower() == state_part
                or t["state"].lower().startswith(state_part)
            )
        ]
        return matches[:limit]

    prefix: List[Town] = []
    contains: List[Town] = []
    for t in towns:
        name = t["city"].lower()
        if name.startswith(q):
            prefix.append(t)
        elif q in name:
            contains.append(t)
        if len(prefix) >= limit:
            break

    result = prefix[:limit]
    if len(result) < limit:
        result += contains[: limit - len(result)]
    return result


def find_town(city: str, state: str) -> Optional[Town]:
    """Exact lookup by city + state code (both case-insensitive)."""
    c, s = city.strip().lower(), state.strip().lower()
    for t in _load_towns():
        if t["city"].lower() == c and t["state"].lower() == s:
            return t
    return None
