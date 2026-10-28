"""Thin async client for the public iNaturalist observations API.

No authentication is required for GET requests. We send a descriptive
User-Agent (iNaturalist asks for this) and keep requests modest.

API docs: https://api.inaturalist.org/v1/docs/
"""
from __future__ import annotations

from typing import List

import httpx

from .config import Config
from .models import Threat

BASE_URL = "https://api.inaturalist.org/v1/observations"
USER_AGENT = (
    "invasive-species-alert/0.1 "
    "(open-source conservation early-warning tool; contact: configure me)"
)


def _parse_observation(obs: dict, cfg: Config) -> Threat:
    """Map a raw iNaturalist observation JSON object to a Threat."""
    taxon = obs.get("taxon") or {}
    taxon_id = taxon.get("id")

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

    return Threat(
        observation_id=observation_id,
        taxon_id=int(taxon_id) if taxon_id is not None else -1,
        taxon_name=cfg.taxon_name(int(taxon_id)) if taxon_id is not None else "unknown",
        observed_species=observed_species,
        place_guess=obs.get("place_guess") or "",
        latitude=lat,
        longitude=lng,
        observed_on=obs.get("observed_on") or "",
        created_at=obs.get("created_at") or "",
        observer=observer,
        url=f"https://www.inaturalist.org/observations/{observation_id}",
    )


async def fetch_recent_observations(cfg: Config) -> List[Threat]:
    """Fetch the most recent observations for the configured taxa + bbox.

    Returns newest-first. Deduplication against previously seen IDs happens
    in the poller, not here.
    """
    bb = cfg.bounding_box
    params = {
        "taxon_id": ",".join(str(i) for i in cfg.taxon_ids),
        "swlat": bb.swlat,
        "swlng": bb.swlng,
        "nelat": bb.nelat,
        "nelng": bb.nelng,
        "order_by": "created_at",
        "order": "desc",
        "per_page": cfg.per_page,
        # Only observations that actually carry coordinates are useful here.
        "geo": "true",
    }
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(BASE_URL, params=params, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    results = data.get("results", []) or []
    return [_parse_observation(obs, cfg) for obs in results]
