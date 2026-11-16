"""Throttled async client for the public iNaturalist API.

No authentication is required for GET requests. We send a descriptive
User-Agent (iNaturalist asks for this), space request starts at least
``min_interval`` seconds apart (across concurrent callers), and retry
429/5xx/transport errors with exponential backoff.

API docs: https://api.inaturalist.org/v1/docs/
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import httpx

from .models import Threat
from .state import ObservationRecord

BASE_URL = "https://api.inaturalist.org/v1"
USER_AGENT = (
    "invasive-species-alert/0.1 "
    "(open-source conservation early-warning tool; contact: configure me)"
)
TAXA_BATCH = 100
SPECIES_COUNTS_PER_PAGE = 500
OBSERVATIONS_PER_PAGE = 200


@dataclass
class SpeciesCount:
    taxon_id: int
    scientific_name: str
    common_name: str
    rank: str
    ancestor_ids: List[int]
    recent_count: int


def parse_observation(obs: dict) -> Tuple[Threat, ObservationRecord]:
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
    taxon_name = (
        (taxon.get("preferred_common_name") or taxon.get("name") or "unknown")
        if taxon_id != -1
        else "unknown"
    )
    quality_grade = obs.get("quality_grade") or ""
    user_id_raw = user.get("id")
    user_id = int(user_id_raw) if user_id_raw is not None else 0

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
        quality_grade=quality_grade,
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
        user_id=user_id,
        quality_grade=quality_grade,
    )
    return threat, record


def _batches(ids: List[int], size: int = TAXA_BATCH):
    for i in range(0, len(ids), size):
        yield ids[i:i + size]


class INatClient:
    def __init__(
        self,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        min_interval: float = 1.0,
        max_retries: int = 3,
        backoff_base: float = 2.0,
        sleep=asyncio.sleep,
        clock=time.monotonic,
    ) -> None:
        self._http = httpx.AsyncClient(
            transport=transport,
            timeout=30.0,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._sleep = sleep
        self._clock = clock
        # Created lazily: on Python 3.9 a Lock binds to the loop current at creation.
        self._lock: Optional[asyncio.Lock] = None
        self._last_start: Optional[float] = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, url: str, params: dict) -> httpx.Response:
        """Send one request, spacing request starts by min_interval."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._last_start is not None:
                wait = self._last_start + self.min_interval - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last_start = self._clock()
            return await self._http.get(url, params=params)

    async def get_json(self, path: str, params: dict) -> dict:
        url = BASE_URL + path
        attempt = 0
        while True:
            try:
                resp = await self._send(url, params)
                if resp.status_code != 429 and resp.status_code < 500:
                    resp.raise_for_status()
                    return resp.json()
                error: Exception = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code} for {url}", request=resp.request, response=resp
                )
            except httpx.TransportError as exc:
                error = exc
            attempt += 1
            if attempt > self.max_retries:
                raise error
            await self._sleep(self.backoff_base ** attempt)

    async def fetch_introduced_species_counts(self, region: dict, d1: str) -> List[SpeciesCount]:
        out: List[SpeciesCount] = []
        page = 1
        while True:
            params = dict(region)
            params.update(
                introduced="true", captive="false", d1=d1,
                per_page=SPECIES_COUNTS_PER_PAGE, page=page,
            )
            data = await self.get_json("/observations/species_counts", params)
            results = data.get("results") or []
            for r in results:
                t = r.get("taxon") or {}
                out.append(SpeciesCount(
                    taxon_id=int(t["id"]),
                    scientific_name=t.get("name") or "",
                    common_name=t.get("preferred_common_name") or "",
                    rank=t.get("rank") or "",
                    ancestor_ids=[int(a) for a in (t.get("ancestor_ids") or [])],
                    recent_count=int(r.get("count") or 0),
                ))
            total = int(data.get("total_results") or 0)
            if not results or page * SPECIES_COUNTS_PER_PAGE >= total:
                return out
            page += 1

    async def fetch_counts_for_taxa(
        self, region: dict, taxon_ids: List[int], d1: Optional[str] = None
    ) -> Dict[int, int]:
        counts: Dict[int, int] = {int(t): 0 for t in taxon_ids}
        for batch in _batches(list(taxon_ids)):
            params = dict(region)
            params.update(
                captive="false",
                taxon_id=",".join(str(t) for t in batch),
                per_page=SPECIES_COUNTS_PER_PAGE,
            )
            if d1:
                params["d1"] = d1
            data = await self.get_json("/observations/species_counts", params)
            for r in data.get("results") or []:
                tid = int((r.get("taxon") or {}).get("id", -1))
                if tid in counts:
                    counts[tid] = int(r.get("count") or 0)
        return counts

    async def fetch_observations_for_taxa(
        self, region: dict, taxon_ids: List[int], d1: str, max_pages: int = 20
    ) -> Tuple[List[Threat], List[ObservationRecord]]:
        threats: List[Threat] = []
        records: List[ObservationRecord] = []
        for batch in _batches(list(taxon_ids)):
            last_id: Optional[int] = None
            for page in range(max_pages):
                params = dict(region)
                params.update(
                    taxon_id=",".join(str(t) for t in batch),
                    captive="false", geo="true", d1=d1,
                    order_by="id", order="desc", per_page=OBSERVATIONS_PER_PAGE,
                )
                if last_id is not None:
                    params["id_below"] = last_id
                data = await self.get_json("/observations", params)
                results = data.get("results") or []
                for obs in results:
                    t, r = parse_observation(obs)
                    threats.append(t)
                    records.append(r)
                if len(results) < OBSERVATIONS_PER_PAGE:
                    break
                last_id = min(int(o["id"]) for o in results)
                if page == max_pages - 1:
                    print(f"[inat] WARNING page cap hit for batch starting {batch[0]}")
        return threats, records

    async def fetch_total_observations(self, region: dict, d1: str, d2: str) -> int:
        params = dict(region)
        params.update(captive="false", d1=d1, d2=d2, per_page=0)
        data = await self.get_json("/observations", params)
        return int(data.get("total_results") or 0)

    async def fetch_taxon(self, taxon_id: int) -> Optional[dict]:
        try:
            data = await self.get_json(f"/taxa/{taxon_id}", {})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        results = data.get("results") or []
        return results[0] if results else None
