"""Thin async client for the public iNaturalist observations API.

No authentication is required for GET requests. We send a descriptive
User-Agent (iNaturalist asks for this) and keep requests modest.

API docs: https://api.inaturalist.org/v1/docs/
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Tuple

import httpx

from .config import Config
from .models import Threat
from .state import ObservationRecord

BASE_URL = "https://api.inaturalist.org/v1/observations"
USER_AGENT = (
    "invasive-species-alert/0.1 "
    "(open-source conservation early-warning tool; contact: configure me)"
)


def _parse_observation(obs: dict, cfg: Config) -> Tuple[Threat, ObservationRecord]:
    """Map a raw iNaturalist observation JSON object to a Threat + record."""
    taxon = obs.get("taxon") or {}
    taxon_id_raw = taxon.get("id")
    taxon_id = int(taxon_id_raw) if taxon_id_raw is not None else -1

    # Coordinates come back as "lat,lng" in the `location` field.
    lat = lng = None
    location = obs.get("location")
    if location and "," in location:
        try:
            lat_s, lng_s = location.split(",", 1)
            lat, lng = float(lat_s), float(lng_s)
        except ValueError:
            lat = lng = None

    user = obs.get("user") or {}
    observer = user.get("login") or user.get("name") or "unknown"

    observed_species = (
        taxon.get("preferred_common_name")
        or taxon.get("name")
        or "Unknown species"
    )

    observation_id = int(obs.get("id"))
    place_guess = obs.get("place_guess") or ""
    observed_on = obs.get("observed_on") or ""
    created_at = obs.get("created_at") or ""
    taxon_name = cfg.taxon_name(taxon_id) if taxon_id != -1 else "unknown"

    threat = Threat(
        observation_id=observation_id,
        taxon_id=taxon_id,
        taxon_name=taxon_name,
        observed_species=observed_species,
        place_guess=place_guess,
        latitude=lat,
        longitude=lng,
        observed_on=observed_on,
        created_at=created_at,
        observer=observer,
        url=f"https://www.inaturalist.org/observations/{observation_id}",
    )

    # For window pruning prefer observed_on (when the animal was seen); fall
    # back to created_at (when it was logged).
    window_ts = ""
    if observed_on:
        window_ts = f"{observed_on}T00:00:00+00:00"
    elif created_at:
        window_ts = created_at

    record = ObservationRecord(
        observation_id=observation_id,
        taxon_id=taxon_id,
        observed_species=observed_species,
        place_guess=place_guess,
        latitude=lat,
        longitude=lng,
        observed_on=observed_on,
        created_at=created_at,
        window_ts=window_ts,
    )
    return threat, record


async def _request_observations(
    cfg: Config,
    *,
    swlat: float,
    swlng: float,
    nelat: float,
    nelng: float,
    taxon_ids: List[int],
    d1: str,
    d2: str | None = None,
    per_page: int | None = None,
) -> Tuple[List[Threat], List[ObservationRecord]]:
    """Core iNaturalist query over an explicit bbox + date range.

    ``d1`` is the inclusive start date (YYYY-MM-DD); ``d2`` is an optional
    inclusive end date. Shared by the background poller (fixed config bbox)
    and the on-demand ``/api/results`` endpoint (user town + radius bbox).
    """
    params = {
        "taxon_id": ",".join(str(i) for i in taxon_ids),
        "swlat": swlat,
        "swlng": swlng,
        "nelat": nelat,
        "nelng": nelng,
        "order_by": "created_at",
        "order": "desc",
        "per_page": per_page if per_page is not None else cfg.per_page,
        # Only observations that actually carry coordinates are useful here.
        "geo": "true",
        # Date window: observed on or after d1 (and on/before d2 if given).
        "d1": d1,
    }
    if d2:
        params["d2"] = d2
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(BASE_URL, params=params, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    results = data.get("results", []) or []
    threats: List[Threat] = []
    records: List[ObservationRecord] = []
    for obs in results:
        t, r = _parse_observation(obs, cfg)
        threats.append(t)
        records.append(r)
    return threats, records


async def fetch_recent_observations(cfg: Config) -> Tuple[List[Threat], List[ObservationRecord]]:
    """Fetch observations for the configured taxa + bbox within the window.

    Returns (threats, records), both newest-first. Deduplication and
    clustering happen in the poller, not here.
    """
    bb = cfg.bounding_box
    window_start = (
        datetime.now(timezone.utc) - timedelta(days=cfg.alert_rules.window_days)
    ).date().isoformat()
    return await _request_observations(
        cfg,
        swlat=bb.swlat,
        swlng=bb.swlng,
        nelat=bb.nelat,
        nelng=bb.nelng,
        taxon_ids=cfg.taxon_ids,
        d1=window_start,
    )


async def fetch_observations_for_area(
    cfg: Config,
    *,
    swlat: float,
    swlng: float,
    nelat: float,
    nelng: float,
    since: str,
    until: str | None = None,
    taxon_ids: List[int] | None = None,
    per_page: int | None = None,
) -> Tuple[List[Threat], List[ObservationRecord]]:
    """On-demand fetch for an explicit area + time range (the settings path).

    ``since`` / ``until`` are inclusive YYYY-MM-DD dates. ``taxon_ids``
    defaults to the configured taxa. Used by ``GET /api/results`` so a user's
    chosen town, radius, and lookback date drive the actual server query.
    """
    return await _request_observations(
        cfg,
        swlat=swlat,
        swlng=swlng,
        nelat=nelat,
        nelng=nelng,
        taxon_ids=taxon_ids if taxon_ids is not None else cfg.taxon_ids,
        d1=since,
        d2=until,
        per_page=per_page,
    )
