"""FastAPI entry point.

Wires together config, the rolling observation store, notifiers, the
background poller, and a web page that streams events via SSE.

Event kinds reaching the page:
  * "assessments" - the current ranked species list changed (refetch results)
  * "alert"       - a species crossed the spread threshold (the real ALERT)
  * "sighting"    - a single new observation (low-key activity feed)

Run with:  uvicorn app.main:app --reload
"""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Body, FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse

from .clustering import cluster_records
from .config import load_config
from .discovery import record_date, window_bounds
from .geo import find_town, haversine_km, km_to_miles, search_towns, within_radius_miles
from .inaturalist import INatClient
from .models import SpeciesAssessment, Threat
from .nearby import filter_near
from .notifiers import ConsoleNotifier, EmailNotifier, SSEBroadcaster
from .poller import Poller
from .state import ObservationStore
from .threats import load_threat_list
from .triage import STATUSES, TriageStore

# --- shared singletons -------------------------------------------------------
cfg = load_config()
threats = load_threat_list(cfg.threat_list_path, cfg.legacy_taxa)
store = ObservationStore(
    retention_days=cfg.discovery.spread_lookback_days, place_id=cfg.place_id
)
client = INatClient()
triage = TriageStore()
# The location setting only accepts cities in the monitored state.
ALLOWED_STATE = (cfg.default_state or "OH").strip().upper()
ALLOWED_STATE_NAME = (cfg.area_name or ALLOWED_STATE).split(",")[0].strip()
broadcaster = SSEBroadcaster()
notifiers = [ConsoleNotifier(), broadcaster]
if cfg.email.enabled:
    notifiers.append(EmailNotifier(cfg.email))
poller = Poller(cfg, store, notifiers, client, threats)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html"),
          "r", encoding="utf-8") as _fh:
    PAGE = _fh.read()


@asynccontextmanager
async def lifespan(app: FastAPI):
    poller.start()
    print(
        f"[startup] watching {cfg.area_name} (place {cfg.place_id}): "
        f"introduced species, {len(threats)} known threats, "
        f"every {cfg.poll_interval_seconds}s",
        flush=True,
    )
    try:
        yield
    finally:
        await poller.stop()
        await client.aclose()


app = FastAPI(title="Invasive Species Early Warning System", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(PAGE)


@app.get("/api/towns")
async def api_towns(q: str = "", limit: int = 10) -> JSONResponse:
    """Autocomplete backend for the location setting.

    Returns up to ``limit`` U.S. towns matching ``q`` as
    ``[{city, state, lat, lng}, ...]``. Accepts either a plain prefix
    ("harris") or a "City, ST" form ("reading, pa"). Returns an empty list
    for queries shorter than 2 characters.
    """
    limit = max(1, min(int(limit), 25))
    return JSONResponse(search_towns(q, limit=limit, state=ALLOWED_STATE))


def _clusters_near(taxon_id, current_start, center, radius_mi):
    """Current-window clusters for one taxon with a member inside the radius."""
    recs = []
    for r in store.records_for_taxon(taxon_id):
        d = record_date(r)
        if d is not None and d >= current_start:
            recs.append(r)
    found = cluster_records(
        recs,
        radius_km=cfg.alert_rules.cluster_radius_km,
        min_occurrences=cfg.alert_rules.min_occurrences,
        window_days=cfg.discovery.recent_window_days,
        taxon_name_fn=lambda _t: "",
    )
    out = []
    for c in found:
        members = {o["observation_id"] for o in c.observations}
        near = any(
            r.observation_id in members
            and within_radius_miles(
                center["lat"], center["lng"], r.latitude, r.longitude, radius_mi)
            for r in recs
            if r.latitude is not None and r.longitude is not None
        )
        if near:
            out.append({
                "count": c.count,
                "radius_km": c.radius_km,
                "place_guess": c.place_guess,
                "first_observed": c.first_observed,
                "last_observed": c.last_observed,
                "center_lat": c.center_lat,
                "center_lng": c.center_lng,
                "observations": c.observations,
            })
    out.sort(key=lambda c: c["last_observed"], reverse=True)
    return out


def _observations_near(taxon_id, current_start, center, radius_mi):
    """Every current-window sighting of one taxon inside the radius, newest first."""
    out = []
    for r in store.records_for_taxon(taxon_id):
        if r.latitude is None or r.longitude is None:
            continue
        d = record_date(r)
        if d is None or d < current_start:
            continue
        # Same test filter_near uses for nearby_count, so the counts agree.
        if not within_radius_miles(
                center["lat"], center["lng"], r.latitude, r.longitude, radius_mi):
            continue
        km = haversine_km(center["lat"], center["lng"], r.latitude, r.longitude)
        out.append({
            "observation_id": r.observation_id,
            "url": f"https://www.inaturalist.org/observations/{r.observation_id}",
            "observed_on": d.isoformat(),
            "place_guess": r.place_guess,
            "quality_grade": r.quality_grade,
            "distance_mi": round(km_to_miles(km), 1),
        })
    out.sort(key=lambda o: (o["observed_on"], o["observation_id"]), reverse=True)
    return out


@app.post("/api/triage")
async def api_triage(payload: dict = Body(...)) -> JSONResponse:
    """Star, dismiss, or clear (status "" / "none") a species by taxon id."""
    try:
        taxon_id = int(payload.get("taxon_id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "taxon_id must be an integer"}, status_code=400)
    try:
        status = triage.set(taxon_id, str(payload.get("status") or ""))
    except ValueError as exc:
        return JSONResponse(
            {"error": str(exc), "allowed": list(STATUSES) + ["none"]},
            status_code=400,
        )
    return JSONResponse({"taxon_id": taxon_id, "status": status})


@app.get("/api/results")
async def api_results(
    town: str = "", state: str = "", radius_mi: float = -1.0
) -> JSONResponse:
    """Ranked species with current-window sightings near a town.

    Served entirely from the poller's in-memory assessments and the
    observation store; makes no network calls.
    """
    town = (town or "").strip()
    state = (state or "").strip()
    if not town:
        town, state = cfg.default_town, cfg.default_state
    if radius_mi < 0:
        radius_mi = cfg.default_radius_mi
    radius_mi = max(1.0, min(float(radius_mi), 500.0))

    if state and state.upper() not in (ALLOWED_STATE, ALLOWED_STATE_NAME.upper()):
        return JSONResponse(
            {"error": f"Only {ALLOWED_STATE_NAME} cities are supported", "center": None,
             "radius_mi": radius_mi, "assessments": [],
             "counts": {"threat": 0, "new": 0, "alert": 0}},
            status_code=404,
        )

    center = find_town(town, ALLOWED_STATE)
    if center is None:
        hits = search_towns(town, limit=1, state=ALLOWED_STATE)
        center = hits[0] if hits else None
    if center is None:
        return JSONResponse(
            {"error": f"Unknown {ALLOWED_STATE_NAME} city: {town!r}", "center": None,
             "radius_mi": radius_mi, "assessments": [],
             "counts": {"threat": 0, "new": 0, "alert": 0}},
            status_code=404,
        )

    if poller.bounds is not None:
        current_start = poller.bounds.current_start
    else:
        current_start = window_bounds(
            datetime.now(timezone.utc).date(), cfg.discovery
        ).current_start

    if not poller.ever_succeeded and not poller.assessments:
        return JSONResponse(
            {"center": center, "radius_mi": radius_mi, "assessments": [],
             "counts": {"threat": 0, "new": 0, "alert": 0},
             "error": None, "pending": True}
        )

    items = filter_near(
        poller.assessments, store.records_for_taxon,
        center["lat"], center["lng"], radius_mi, current_start,
    )
    for item in items:
        item["triage"] = triage.get(item["taxon_id"])
        item["clusters"] = (
            _clusters_near(item["taxon_id"], current_start, center, radius_mi)
            if item.get("has_cluster") else []
        )
        # Multiple nearby sightings in the window -> list them all.
        item["observations"] = (
            _observations_near(item["taxon_id"], current_start, center, radius_mi)
            if item.get("nearby_count", 0) >= 2 else []
        )
    # Starred first; dismissed sink to the bottom. Stable, so rank order holds.
    order = {"starred": 0, "": 1, "dismissed": 2}
    items.sort(key=lambda i: order.get(i["triage"], 1))

    error = None

    return JSONResponse(
        {
            "center": center,
            "radius_mi": radius_mi,
            "assessments": items,
            "counts": {
                "threat": sum(1 for i in items
                              if i["track"] == "threat" and i["triage"] != "dismissed"),
                "new": sum(1 for i in items
                           if i["track"] == "new" and i["triage"] != "dismissed"),
                "alert": sum(1 for i in items
                             if i["priority"] == "ALERT" and i["triage"] != "dismissed"),
                "starred": sum(1 for i in items if i["triage"] == "starred"),
                "dismissed": sum(1 for i in items if i["triage"] == "dismissed"),
            },
            "error": error,
            "pending": False,
            "window_days": cfg.discovery.recent_window_days,
        }
    )


@app.post("/test-alert")
@app.get("/test-alert")
async def test_alert() -> JSONResponse:
    """Inject a synthetic ALERT through the real notifier pipeline.

    Bypasses the re-alert rules on purpose so it always shows up.
    """
    now = datetime.now(timezone.utc).isoformat()
    a = SpeciesAssessment(
        taxon_id=0,
        scientific_name="Lycorma delicatula",
        common_name="TEST — Spotted Lanternfly (synthetic alert)",
        track="threat",
        priority="ALERT",
        reason="Synthetic test alert",
        recent_count=3,
        all_time_count=3,
        new_cells=2,
        cells_current=2,
        observers_current=3,
        observers_prior=0,
        observer_growth=3.0,
        has_cluster=True,
        spread_score=3.0,
        confirmed_count=3,
        unconfirmed_count=0,
        threat_source="test endpoint",
        latest_observation_url="https://www.inaturalist.org/observations/0",
        center_lat=39.9612,
        center_lng=-82.9988,
        assessed_at=now,
    )
    await poller._dispatch_alert(a)
    return JSONResponse({"dispatched": True, "alert": a.to_dict()})


@app.post("/test-sighting")
@app.get("/test-sighting")
async def test_sighting() -> JSONResponse:
    """Inject a single synthetic sighting (the low-key feed event)."""
    now = datetime.now(timezone.utc).isoformat()
    t = Threat(
        observation_id=0,
        taxon_id=0,
        taxon_name="Spotted Lanternfly",
        observed_species="TEST — single sighting",
        place_guess="Columbus, Ohio, US",
        latitude=39.9612,
        longitude=-82.9988,
        observed_on=now[:10],
        created_at=now,
        observer="test-endpoint",
        url="https://www.inaturalist.org/observations/0",
        quality_grade="research",
        track="threat",
    )
    await poller._stream_sighting(t)
    return JSONResponse({"dispatched": True, "sighting": t.to_dict()})


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "place_id": cfg.place_id,
            "threat_list_size": len(threats),
            "last_poll_at": poller.last_poll_at,
            "last_poll_error": poller.last_poll_error,
            "total_alerts": poller.total_alerts,
            "total_sightings": poller.total_sightings,
            "observations_in_window": len(store),
            "tracks": {
                "threat": sum(1 for a in poller.assessments if a.track == "threat"),
                "new": sum(1 for a in poller.assessments if a.track == "new"),
            },
            "alerting_now": sum(1 for a in poller.assessments if a.priority == "ALERT"),
            "connected_clients": broadcaster.client_count,
        }
    )


def _status_payload() -> dict:
    return {
        "area_name": cfg.area_name,
        "place_id": cfg.place_id,
        "last_poll_at": poller.last_poll_at,
        "last_poll_error": poller.last_poll_error,
        "total_alerts": poller.total_alerts,
        "total_sightings": poller.total_sightings,
        "watching": len(poller.assessments),
    }


@app.get("/stream")
async def stream(request: Request) -> StreamingResponse:
    queue = await broadcaster.subscribe()

    async def event_generator():
        # Bootstrap: status, the ranked list, then recent alerts and sightings.
        yield f"event: status\ndata: {json.dumps(_status_payload())}\n\n"
        payload = {
            "assessments": [a.to_dict() for a in poller.assessments],
            "assessed_at": poller.assessments[0].assessed_at if poller.assessments else "",
        }
        yield f"event: assessments\ndata: {json.dumps(payload)}\n\n"
        for alert in poller.recent_alerts[-50:]:
            yield f"event: alert\ndata: {json.dumps(alert)}\n\n"
        for sighting in poller.recent_sightings[-50:]:
            yield f"event: sighting\ndata: {json.dumps(sighting)}\n\n"

        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    # Broadcaster queues fully-rendered SSE event strings.
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield event
                except asyncio.TimeoutError:
                    # Heartbeat: refresh status + keep the connection alive.
                    yield f"event: status\ndata: {json.dumps(_status_payload())}\n\n"
        finally:
            await broadcaster.unsubscribe(queue)

    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        event_generator(), media_type="text/event-stream", headers=headers
    )
