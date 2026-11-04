"""FastAPI entry point.

Wires together config, the rolling observation store, notifiers, the
background poller, and a bare-bones web page that streams events via SSE.

Two event kinds reach the page:
  * "sighting" — a single new observation (low-key activity feed)
  * "cluster"  — a spatial cluster that crossed the threshold (the real ALERT)

Run with:  uvicorn app.main:app --reload
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse

from .config import load_config
from .clustering import cluster_records
from .geo import bbox_around, find_town, search_towns, within_radius_miles, miles_to_km
from .inaturalist import fetch_observations_for_area
from .notifiers import ConsoleNotifier, EmailNotifier, SSEBroadcaster
from .poller import Poller
from .state import ObservationStore

# --- shared singletons, populated on startup --------------------------------
cfg = load_config()
store = ObservationStore(window_days=cfg.alert_rules.window_days)
broadcaster = SSEBroadcaster()
notifiers = [ConsoleNotifier(), broadcaster]
if cfg.email.enabled:
    notifiers.append(EmailNotifier(cfg.email))
poller = Poller(cfg, store, notifiers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    poller.start()
    r = cfg.alert_rules
    print(
        f"[startup] watching {cfg.area_name} for {len(cfg.taxa)} taxa "
        f"every {cfg.poll_interval_seconds}s | alert rule: "
        f">={r.min_occurrences} sightings within {r.cluster_radius_km:g} km "
        f"in {r.window_days} days",
        flush=True,
    )
    try:
        yield
    finally:
        await poller.stop()


app = FastAPI(title="Invasive Species Early Warning", lifespan=lifespan)

# iNaturalist's public dataset effectively starts in 2008 (the site's launch
# year). The "since" date picker is bounded to [EARLIEST_DATA_DATE, today] so a
# user can't ask for data from before the API has any, or from the future.
EARLIEST_DATA_DATE = "2008-01-01"


PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Invasive Species Early Warning</title>
  <style>
    body { font-family: ui-monospace, Menlo, Consolas, monospace;
           margin: 1.5rem; line-height: 1.4; color: #222; }
    #status { color: #555; margin-bottom: 1rem; }
    h1 { margin-bottom: 0.2rem; }
    .hint { color: #888; font-size: 0.85rem; margin-bottom: 1rem; }

    /* ---- settings panel ---- */
    #settings { border: 1px solid #ddd; border-radius: 6px; padding: 0.75rem 1rem;
                margin-bottom: 1rem; background: #fafafa; }
    #settings fieldset { border: none; margin: 0; padding: 0 0 0.5rem 0; }
    #settings label { font-weight: 700; margin-right: 0.4rem; }
    #settings input, #settings select {
        font: inherit; padding: 0.2rem 0.3rem; }
    .field { display: inline-block; margin: 0.2rem 1rem 0.2rem 0;
             position: relative; }
    #town-input { width: 16rem; }
    #town-results { position: absolute; left: 0; top: 1.9rem; z-index: 10;
                    background: #fff; border: 1px solid #bbb; border-radius: 4px;
                    min-width: 16rem; max-height: 14rem; overflow-y: auto;
                    box-shadow: 0 2px 6px rgba(0,0,0,0.12); display: none; }
    #town-results div { padding: 0.25rem 0.5rem; cursor: pointer; }
    #town-results div:hover, #town-results div.active { background: #e8f0fe; }
    .selected-town { color: #1a5; font-weight: 700; }
    .filter-note { color: #888; font-size: 0.85rem; margin-top: 0.3rem; }
    button { font: inherit; padding: 0.2rem 0.6rem; cursor: pointer; }

    /* ---- feed ---- */
    .row { padding: 0.25rem 0.4rem; border-bottom: 1px solid #eee; }
    .cluster { background: #fff3f3; border-left: 4px solid #cc2b2b;
               font-weight: 600; color: #8a1010; }
    .sighting { color: #555; }
    .tag { display: inline-block; min-width: 5.5rem; font-weight: 700; }
    .cluster .tag { color: #cc2b2b; }
    .sighting .tag { color: #999; }

    /* ---- on-demand cluster search results ---- */
    #results { margin-bottom: 1.5rem; }
    #results-note { margin-bottom: 0.5rem; }
    .results-summary { font-weight: 700; margin: 0.4rem 0; }
    .result-cluster { background: #fff3f3; border-left: 4px solid #cc2b2b;
                      padding: 0.4rem 0.6rem; margin: 0.35rem 0;
                      border-radius: 4px; }
    .result-cluster .rc-head { font-weight: 700; color: #8a1010; }
    .result-cluster .rc-meta { color: #666; font-size: 0.85rem; }
    .result-cluster a { color: #1a5bb8; }
    .results-empty { color: #888; font-style: italic; }
    .results-error { color: #b00; font-weight: 700; }
    h2 { font-size: 1.05rem; margin: 1.2rem 0 0.3rem; }
  </style>
</head>
<body>
  <h1>Invasive Species Early Warning</h1>
  <div class="hint">Red rows are ALERTS (a cluster crossed the threshold).
     Grey rows are individual sightings (raw activity feed).</div>

  <div id="settings">
    <fieldset>
      <div class="field">
        <label for="town-input">Location</label>
        <input id="town-input" type="text" autocomplete="off"
               placeholder="type a U.S. town, e.g. Harrisburg, PA">
        <div id="town-results"></div>
      </div>
      <div class="field">
        <label for="radius-input">Radius (mi)</label>
        <input id="radius-input" type="number" min="1" max="500" step="1" value="50">
      </div>
      <div class="field">
        <label for="from-date">Alerts since</label>
        <input id="from-date" type="date">
      </div>
      <div class="field">
        <button id="search-clusters" type="button">Search clusters</button>
      </div>
      <div class="field">
        <button id="clear-filters" type="button">Clear filters</button>
      </div>
    </fieldset>
    <div class="filter-note" id="filter-note">
      No location filter — showing everything the server reports.</div>
  </div>

  <div id="results">
    <div id="results-note" class="hint">
      Pick a town, radius, and "since" date, then <b>Search clusters</b> to
      pull live observations for that area and group them into spatial
      clusters.</div>
    <div id="results-log"></div>
  </div>

  <h2>Live activity feed</h2>
  <div id="status">connecting…</div>
  <div id="log"></div>

  <script>
    const log = document.getElementById('log');
    const status = document.getElementById('status');
    const townInput = document.getElementById('town-input');
    const townResults = document.getElementById('town-results');
    const radiusInput = document.getElementById('radius-input');
    const fromDate = document.getElementById('from-date');
    const filterNote = document.getElementById('filter-note');
    const clearBtn = document.getElementById('clear-filters');
    const searchBtn = document.getElementById('search-clusters');
    const resultsLog = document.getElementById('results-log');
    const resultsNote = document.getElementById('results-note');

    // --- current filter state -------------------------------------------
    // center = {lat, lng, label} or null (no location filter).
    const filters = { center: null, radiusMiles: 50, fromDate: null };

    // Feed mode:
    //   'live'   — the feed mirrors the live SSE stream for the configured
    //              area (no location chosen).
    //   'search' — a location is set, so the feed is driven by the pings the
    //              server returns for the chosen town + radius + date, kept
    //              in sync with the cluster search above.
    let feedMode = 'live';

    // Keep every LIVE SSE event so toggling back to live mode re-renders
    // instantly without waiting for new server events.
    // Each item: { kind, data, lat, lng, dateStr, text }
    const items = [];

    // --- distance (haversine, miles) ------------------------------------
    function distanceMiles(lat1, lng1, lat2, lng2) {
      const toRad = (d) => d * Math.PI / 180;
      const R = 3958.7613; // mean Earth radius in miles
      const dLat = toRad(lat2 - lat1);
      const dLng = toRad(lng2 - lng1);
      const a = Math.sin(dLat / 2) ** 2 +
                Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) *
                Math.sin(dLng / 2) ** 2;
      return 2 * R * Math.asin(Math.sqrt(a));
    }

    // Does an item pass the current location + time filters?
    function passes(item) {
      // Time filter: compare the item's representative date to fromDate.
      if (filters.fromDate && item.dateStr) {
        if (item.dateStr < filters.fromDate) return false;
      }
      // Location filter: need a center AND the item to have coordinates.
      if (filters.center) {
        if (item.lat == null || item.lng == null) return false;
        const d = distanceMiles(filters.center.lat, filters.center.lng,
                                item.lat, item.lng);
        if (d > filters.radiusMiles) return false;
      }
      return true;
    }

    function renderRow(item) {
      const div = document.createElement('div');
      div.className = 'row ' + item.kind;
      const tag = (item.kind === 'cluster') ? '[ALERT]' : '[sighting]';
      div.textContent = tag + ' ' + item.text;
      return div;
    }

    // Rebuild the LIVE feed from `items` applying current filters.
    // (Used only in 'live' mode; 'search' mode fills the feed from the
    // server's pings via renderFeedFromPings.)
    function rerender() {
      if (feedMode !== 'live') return;
      log.textContent = '';
      let shown = 0;
      for (const item of items) {
        if (!passes(item)) continue;
        log.prepend(renderRow(item));
        shown++;
      }
      updateFilterNote(shown, items.length, 'live');
    }

    // Fill the live feed from a /api/results response (search mode).
    // Alerts (clusters) are rendered first, then individual sightings — both
    // already scoped to the selected radius + time frame by the server.
    function renderFeedFromPings(pings, clusters, total) {
      log.textContent = '';

      // ALERT rows: spatial clusters for the chosen radius + since-date.
      for (const cl of (clusters || [])) {
        const loc = cl.place_guess ||
          (cl.center_lat.toFixed(4) + ', ' + cl.center_lng.toFixed(4));
        const text = cl.count + 'x ' + cl.observed_species +
               ' within ' + cl.radius_km.toFixed(1) + ' km near ' + loc +
               ' (' + (cl.first_observed || '?') + ' → ' +
               (cl.last_observed || '?') + ')';
        const div = document.createElement('div');
        div.className = 'row cluster';
        div.textContent = '[ALERT] ' + text;
        log.appendChild(div);
      }

      // Sighting rows: individual pings, newest-first from the API.
      for (const t of pings) {
        const loc = t.place_guess ||
          ((t.latitude != null && t.longitude != null)
            ? (t.latitude.toFixed(4) + ', ' + t.longitude.toFixed(4))
            : 'unknown location');
        const text = (t.observed_on || '') + ' ' + t.observed_species +
                     ' @ ' + loc + '  ' + t.url;
        const div = document.createElement('div');
        div.className = 'row sighting';
        div.textContent = '[sighting] ' + text;
        log.appendChild(div);
      }
      updateFilterNote(pings.length, total, 'search', (clusters || []).length);
    }

    function updateFilterNote(shown, total, mode, alertCount) {
      const parts = [];
      if (filters.center) {
        parts.push('within ' + filters.radiusMiles + ' mi of ' +
                   filters.center.label);
      } else {
        parts.push('no location filter');
      }
      // Always list the time frame the feed covers.
      parts.push(filters.fromDate ? 'since ' + filters.fromDate
                                  : 'default time window');
      const verb = (mode === 'search')
        ? (alertCount || 0) + ' alert' + ((alertCount === 1) ? '' : 's') +
          ' + ' + shown + ' ping' + (shown === 1 ? '' : 's') +
          ' for your settings'
        : 'Showing ' + shown + ' of ' + total + ' live events';
      filterNote.textContent = verb + ' — ' + parts.join(', ') + '.';
    }

    // Append a new live SSE event; show it only in live mode + if it passes.
    function addItem(kind, data, lat, lng, dateStr, text) {
      const item = { kind, data, lat, lng, dateStr, text };
      items.push(item);
      if (feedMode !== 'live') return;      // search mode owns the feed
      if (passes(item)) log.prepend(renderRow(item));
      updateFilterNote(countShown(), items.length, 'live');
    }

    function countShown() {
      return items.filter(passes).length;
    }

    // --- town autocomplete ----------------------------------------------
    let acTimer = null;
    let acActive = -1;
    let acList = [];

    townInput.addEventListener('input', () => {
      const q = townInput.value.trim();
      filters.center = null;             // typing invalidates a prior pick
      townInput.classList.remove('selected-town');
      clearTimeout(acTimer);
      // No location selected => the feed reverts to the live stream.
      if (feedMode !== 'live') { feedMode = 'live'; rerender(); renderStatus(); }
      if (q.length < 2) { hideResults(); rerender(); return; }
      acTimer = setTimeout(() => fetchTowns(q), 150);
      rerender();
    });

    async function fetchTowns(q) {
      try {
        const resp = await fetch('/api/towns?q=' + encodeURIComponent(q));
        if (!resp.ok) return;
        acList = await resp.json();
        showResults(acList);
      } catch (_) { /* ignore transient fetch errors */ }
    }

    function showResults(list) {
      townResults.textContent = '';
      acActive = -1;
      if (!list.length) { hideResults(); return; }
      list.forEach((t, i) => {
        const d = document.createElement('div');
        d.textContent = t.city + ', ' + t.state;
        d.addEventListener('mousedown', (e) => {
          e.preventDefault();      // keep focus; fire before blur
          pickTown(t);
        });
        townResults.appendChild(d);
      });
      townResults.style.display = 'block';
    }

    function hideResults() { townResults.style.display = 'none'; }

    function pickTown(t) {
      filters.center = { lat: t.lat, lng: t.lng, label: t.city + ', ' + t.state };
      townInput.value = t.city + ', ' + t.state;
      townInput.classList.add('selected-town');
      hideResults();
      // Selecting a location drives both the cluster search AND the feed.
      feedMode = 'search';
      searchClusters();
    }

    townInput.addEventListener('keydown', (e) => {
      const rows = townResults.children;
      if (townResults.style.display !== 'block' || !rows.length) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        acActive = Math.min(acActive + 1, rows.length - 1);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        acActive = Math.max(acActive - 1, 0);
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (acActive >= 0 && acList[acActive]) pickTown(acList[acActive]);
        return;
      } else if (e.key === 'Escape') {
        hideResults();
        return;
      } else {
        return;
      }
      for (let i = 0; i < rows.length; i++)
        rows[i].classList.toggle('active', i === acActive);
    });

    townInput.addEventListener('blur', () => setTimeout(hideResults, 120));

    // Debounced re-search when a setting changes while a location is active.
    let searchTimer = null;
    function scheduleSearchOrRerender() {
      if (feedMode === 'search' && filters.center) {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(searchClusters, 300);
      } else {
        rerender();
      }
    }

    radiusInput.addEventListener('input', () => {
      const v = parseFloat(radiusInput.value);
      filters.radiusMiles = (isNaN(v) || v <= 0) ? 50 : v;
      scheduleSearchOrRerender();
    });

    fromDate.addEventListener('input', () => {
      // Guard against manual out-of-range entry (keyboard-typed dates ignore
      // the min/max the picker enforces for click selection).
      let v = fromDate.value || null;
      if (v && fromDate.max && v > fromDate.max) { v = fromDate.max; fromDate.value = v; }
      if (v && fromDate.min && v < fromDate.min) { v = fromDate.min; fromDate.value = v; }
      filters.fromDate = v;
      scheduleSearchOrRerender();
    });

    clearBtn.addEventListener('click', () => {
      filters.center = null;
      filters.fromDate = null;
      filters.radiusMiles = 50;
      townInput.value = '';
      townInput.classList.remove('selected-town');
      radiusInput.value = '50';
      fromDate.value = '';
      hideResults();
      // Back to the live stream for the feed; clear the search results.
      feedMode = 'live';
      resultsLog.textContent = '';
      resultsNote.innerHTML =
        'Pick a town, radius, and "since" date, then <b>Search clusters</b> ' +
        'to pull live observations for that area and group them into ' +
        'spatial clusters.';
      rerender();
      renderStatus();
    });

    // --- on-demand cluster search (server-driven settings) --------------
    // Turns the town + radius + "since" date into a live server query that
    // returns spatial clusters (Card 1: all pings filtered into clusters).
    function escapeHtml(s) {
      return String(s == null ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    async function searchClusters() {
      const params = new URLSearchParams();
      // Prefer a chosen town; otherwise use whatever text is in the box.
      if (filters.center) {
        params.set('town', filters.center.label.split(',')[0].trim());
        const st = filters.center.label.split(',')[1];
        if (st) params.set('state', st.trim());
      } else if (townInput.value.trim()) {
        params.set('town', townInput.value.trim());
      }
      params.set('radius_mi', String(filters.radiusMiles || 50));
      if (filters.fromDate) params.set('since', filters.fromDate);

      // A location-scoped search also owns the live feed.
      if (filters.center) feedMode = 'search';

      resultsNote.textContent = 'Searching…';
      resultsLog.textContent = '';
      if (feedMode === 'search') log.textContent = '';
      try {
        const resp = await fetch('/api/results?' + params.toString());
        const data = await resp.json();
        renderResults(data, resp.ok);
      } catch (err) {
        resultsNote.innerHTML =
          '<span class="results-error">Search failed: ' +
          escapeHtml(err.message) + '</span>';
      }
    }

    function renderResults(data, ok) {
      resultsLog.textContent = '';
      if (!ok || data.error) {
        resultsNote.innerHTML =
          '<span class="results-error">' +
          escapeHtml(data.error || 'Search failed.') + '</span>';
        // A failed search shouldn't leave the feed blank — fall back to live.
        if (feedMode === 'search') { feedMode = 'live'; rerender(); renderStatus(); }
        return;
      }

      // Feed: in search mode, mirror the server's alerts + pings for the
      // chosen area (both scoped to the selected radius and time frame).
      if (feedMode === 'search') {
        renderFeedFromPings(
          data.pings || [], data.clusters || [], (data.counts || {}).pings || 0);
        renderStatus();   // reflect the selected location in the status line
      }

      const where = data.center
        ? (data.center.city + ', ' + data.center.state +
           ' (within ' + data.radius_mi + ' mi)')
        : 'the configured area';
      const c = data.counts || { pings: 0, clusters: 0, clustered_pings: 0 };
      resultsNote.innerHTML =
        '<span class="results-summary">' + c.clusters + ' cluster' +
        (c.clusters === 1 ? '' : 's') + ' from ' + c.pings +
        ' ping' + (c.pings === 1 ? '' : 's') + ' near ' +
        escapeHtml(where) + ' since ' + escapeHtml(data.since) + '.</span>';

      if (!data.clusters.length) {
        const d = document.createElement('div');
        d.className = 'results-empty';
        d.textContent = c.pings
          ? 'No clusters: ' + c.pings +
            ' scattered ping(s) found, but none dense enough to form a cluster.'
          : 'No observations found for this area and time range.';
        resultsLog.appendChild(d);
        return;
      }

      for (const cl of data.clusters) {
        const div = document.createElement('div');
        div.className = 'result-cluster';
        const loc = cl.place_guess ||
          (cl.center_lat.toFixed(4) + ', ' + cl.center_lng.toFixed(4));
        const map = 'https://www.google.com/maps?q=' +
          cl.center_lat.toFixed(5) + ',' + cl.center_lng.toFixed(5);
        div.innerHTML =
          '<div class="rc-head">' + cl.count + '× ' +
          escapeHtml(cl.observed_species) + '</div>' +
          '<div class="rc-meta">within ' + cl.radius_km.toFixed(1) +
          ' km near ' + escapeHtml(loc) + ' · ' +
          escapeHtml(cl.first_observed || '?') + ' → ' +
          escapeHtml(cl.last_observed || '?') +
          ' · <a href="' + map + '" target="_blank" rel="noopener">map</a>' +
          '</div>';
        resultsLog.appendChild(div);
      }
    }

    searchBtn.addEventListener('click', searchClusters);
    const es = new EventSource('/stream');

    // Last status payload from the server, so we can re-render the status
    // line when the feed mode changes (e.g. the user selects a location).
    let lastStatus = null;

    function renderStatus() {
      if (!lastStatus) return;
      const s = lastStatus;
      if (feedMode === 'search' && filters.center) {
        // The feed is scoped to the user's settings, not the poller's area.
        const parts = [
          'Showing ' + filters.center.label,
          'within ' + filters.radiusMiles + ' mi',
          filters.fromDate ? 'since ' + filters.fromDate
                           : 'default time window',
          'rule: >=' + s.min_occurrences + ' to form an alert',
          'live iNaturalist data (not the background monitor)',
        ];
        status.textContent = parts.join(' | ');
      } else {
        status.textContent =
          'Watching ' + s.area_name + ' | taxa: ' + s.taxa_count +
          ' | rule: >=' + s.min_occurrences + ' within ' + s.cluster_radius_km +
          ' km / ' + s.window_days + ' days' +
          ' | last poll: ' + (s.last_poll_at || 'pending') +
          ' | cluster alerts: ' + s.total_alerts +
          ' | sightings: ' + s.total_sightings +
          (s.last_poll_error ? ' | ERROR: ' + s.last_poll_error : '');
      }
    }

    es.addEventListener('status', (e) => {
      lastStatus = JSON.parse(e.data);
      // Bound the "since" date picker: no earlier than the API's data, no
      // later than today. Applied once we learn the bounds from the server.
      if (lastStatus.earliest_date) fromDate.min = lastStatus.earliest_date;
      if (lastStatus.today) fromDate.max = lastStatus.today;
      renderStatus();
    });

    es.addEventListener('sighting', (e) => {
      const t = JSON.parse(e.data);
      const loc = t.place_guess ||
        ((t.latitude != null && t.longitude != null)
          ? (t.latitude.toFixed(4) + ', ' + t.longitude.toFixed(4))
          : 'unknown location');
      const text = (t.observed_on || '') + ' ' + t.observed_species +
                   ' @ ' + loc + '  ' + t.url;
      // Date used for the time filter: observed_on, else created_at's date.
      const dateStr = t.observed_on || (t.created_at || '').slice(0, 10) || null;
      addItem('sighting', t, t.latitude, t.longitude, dateStr, text);
    });

    es.addEventListener('cluster', (e) => {
      const c = JSON.parse(e.data);
      const loc = c.place_guess ||
        (c.center_lat.toFixed(4) + ', ' + c.center_lng.toFixed(4));
      const text = c.count + 'x ' + c.observed_species +
             ' within ' + c.radius_km + ' km near ' + loc +
             ' (last ' + c.window_days + ' days, ' +
             c.first_observed + ' → ' + c.last_observed + ')';
      // A cluster is "recent" by its latest observation date.
      const dateStr = c.last_observed ||
                      (c.detected_at || '').slice(0, 10) || null;
      addItem('cluster', c, c.center_lat, c.center_lng, dateStr, text);
    });

    es.onerror = () => { status.textContent = 'disconnected — retrying…'; };
  </script>
</body>
</html>
"""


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
    return JSONResponse(search_towns(q, limit=limit))


@app.get("/api/results")
async def api_results(
    town: str = "",
    state: str = "",
    radius_mi: float = 50.0,
    since: str = "",
    until: str = "",
) -> JSONResponse:
    """On-demand, settings-driven query that returns spatial clusters.

    This is the server side of the three "doing" cards:
      * location  — ``town`` (+ optional ``state``) resolves to a center; a
        ``radius_mi`` box drives the iNaturalist query and a circular filter.
      * time      — ``since`` / ``until`` (YYYY-MM-DD) bound the query window;
        ``since`` defaults to the configured window if omitted.
      * clustering — all matching pings are run through the clustering engine
        and returned AS clusters (plus the raw pings for context).

    Response shape::

        {
          "center": {"city", "state", "lat", "lng"} | null,
          "radius_mi": float,
          "since": "YYYY-MM-DD", "until": "YYYY-MM-DD" | null,
          "clusters": [ClusterAlert, ...],
          "pings": [Threat, ...],      # raw observations inside the radius
          "counts": {"pings": N, "clusters": M, "clustered_pings": K},
          "error": str | null,
        }
    """
    from datetime import datetime, timedelta, timezone

    # --- resolve the location -------------------------------------------
    town = (town or "").strip()
    state = (state or "").strip()
    center = None
    if town:
        if state:
            center = find_town(town, state)
        if center is None:
            # Fall back to best autocomplete match (handles "City, ST" too).
            query = f"{town}, {state}" if state else town
            hits = search_towns(query, limit=1)
            center = hits[0] if hits else None
        if center is None:
            return JSONResponse(
                {"error": f"Unknown town: {town!r}", "clusters": [], "pings": [],
                 "center": None, "radius_mi": radius_mi, "since": since or None,
                 "until": until or None,
                 "counts": {"pings": 0, "clusters": 0, "clustered_pings": 0}},
                status_code=404,
            )

    # --- resolve the time window ----------------------------------------
    radius_mi = max(1.0, min(float(radius_mi), 500.0))
    if not since:
        since = (
            datetime.now(timezone.utc)
            - timedelta(days=cfg.alert_rules.window_days)
        ).date().isoformat()
    until_val = until or None

    # A date window implies a "window_days" for display on each cluster.
    try:
        d1 = datetime.fromisoformat(since).date()
        d2 = (
            datetime.fromisoformat(until_val).date()
            if until_val else datetime.now(timezone.utc).date()
        )
        window_days = max((d2 - d1).days, 1)
    except ValueError:
        return JSONResponse(
            {"error": "since/until must be YYYY-MM-DD", "clusters": [], "pings": [],
             "center": center, "radius_mi": radius_mi, "since": since,
             "until": until_val,
             "counts": {"pings": 0, "clusters": 0, "clustered_pings": 0}},
            status_code=400,
        )

    # Clamp the window to [EARLIEST_DATA_DATE, today]: never before the API has
    # data, never into the future.
    earliest = datetime.fromisoformat(EARLIEST_DATA_DATE).date()
    today = datetime.now(timezone.utc).date()
    if d1 < earliest:
        d1 = earliest
    if d1 > today:
        d1 = today
    if d2 > today:
        d2 = today
    since = d1.isoformat()
    until_val = until_val and min(d2, today).isoformat()
    window_days = max((d2 - d1).days, 1)

    # --- bounding box from the town + radius ----------------------------
    if center is not None:
        box = bbox_around(center["lat"], center["lng"], radius_mi)
    else:
        bb = cfg.bounding_box  # no town => fall back to the configured area
        box = {"swlat": bb.swlat, "swlng": bb.swlng,
               "nelat": bb.nelat, "nelng": bb.nelng}

    # --- fetch, radius-filter, cluster ----------------------------------
    try:
        threats, records = await fetch_observations_for_area(
            cfg,
            swlat=box["swlat"], swlng=box["swlng"],
            nelat=box["nelat"], nelng=box["nelng"],
            since=since, until=until_val,
        )
    except Exception as exc:
        return JSONResponse(
            {"error": f"{type(exc).__name__}: {exc}", "clusters": [], "pings": [],
             "center": center, "radius_mi": radius_mi, "since": since,
             "until": until_val,
             "counts": {"pings": 0, "clusters": 0, "clustered_pings": 0}},
            status_code=502,
        )

    # The bbox is a superset of the circle; trim to the exact radius.
    if center is not None:
        kept = [
            (t, r)
            for t, r in zip(threats, records)
            if r.latitude is not None and r.longitude is not None
            and within_radius_miles(
                center["lat"], center["lng"], r.latitude, r.longitude, radius_mi
            )
        ]
        threats = [t for t, _ in kept]
        records = [r for _, r in kept]

    clusters = cluster_records(
        records,
        radius_km=miles_to_km(radius_mi),
        min_occurrences=cfg.alert_rules.min_occurrences,
        window_days=window_days,
        taxon_name_fn=cfg.taxon_name,
    )
    clustered_ping_count = sum(len(c.observation_ids) for c in clusters)

    return JSONResponse(
        {
            "center": center,
            "radius_mi": radius_mi,
            "since": since,
            "until": until_val,
            "clusters": [c.to_dict() for c in clusters],
            "pings": [t.to_dict() for t in threats],
            "counts": {
                "pings": len(threats),
                "clusters": len(clusters),
                "clustered_pings": clustered_ping_count,
            },
            "error": None,
        }
    )


@app.post("/test-alert")
@app.get("/test-alert")
async def test_alert() -> JSONResponse:
    """Inject a synthetic CLUSTER alert through the real notifier pipeline.

    Proves the full alert path works (notifiers + SSE broadcast + buffers)
    without waiting for a real cluster to form. Bypasses the cooldown on
    purpose so it always shows up.
    """
    from datetime import datetime, timezone

    from .models import ClusterAlert

    now = datetime.now(timezone.utc).isoformat()
    r = cfg.alert_rules
    alert = ClusterAlert(
        taxon_id=cfg.taxa[0].id,
        taxon_name=cfg.taxa[0].name,
        observed_species="TEST — Spotted Lanternfly (synthetic cluster)",
        count=r.min_occurrences,
        window_days=r.window_days,
        radius_km=r.cluster_radius_km,
        center_lat=40.2732,
        center_lng=-76.8867,
        place_guess="Test location, Pennsylvania, US",
        first_observed=now[:10],
        last_observed=now[:10],
        observation_ids=[0, 0, 0],
        observation_urls=["https://www.inaturalist.org/observations/0"],
        detected_at=now,
    )
    await poller._dispatch_cluster(alert)
    return JSONResponse({"dispatched": True, "cluster": alert.to_dict()})


@app.post("/test-sighting")
@app.get("/test-sighting")
async def test_sighting() -> JSONResponse:
    """Inject a single synthetic sighting (the low-key feed event)."""
    from datetime import datetime, timezone

    from .models import Threat

    now = datetime.now(timezone.utc).isoformat()
    threat = Threat(
        observation_id=0,
        taxon_id=cfg.taxa[0].id,
        taxon_name=cfg.taxa[0].name,
        observed_species="TEST — single sighting",
        place_guess="Test location, Pennsylvania, US",
        latitude=40.2732,
        longitude=-76.8867,
        observed_on=now[:10],
        created_at=now,
        observer="test-endpoint",
        url="https://www.inaturalist.org/observations/0",
    )
    await poller._stream_sighting(threat)
    return JSONResponse({"dispatched": True, "sighting": threat.to_dict()})


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "last_poll_at": poller.last_poll_at,
            "last_poll_error": poller.last_poll_error,
            "total_alerts": poller.total_alerts,
            "total_sightings": poller.total_sightings,
            "observations_in_window": len(store),
            "connected_clients": broadcaster.client_count,
        }
    )


def _status_payload() -> dict:
    from datetime import datetime, timezone

    r = cfg.alert_rules
    return {
        "area_name": cfg.area_name,
        "taxa_count": len(cfg.taxa),
        "min_occurrences": r.min_occurrences,
        "cluster_radius_km": r.cluster_radius_km,
        "window_days": r.window_days,
        "last_poll_at": poller.last_poll_at,
        "last_poll_error": poller.last_poll_error,
        "total_alerts": poller.total_alerts,
        "total_sightings": poller.total_sightings,
        # Date-picker bounds for the "since" setting.
        "earliest_date": EARLIEST_DATA_DATE,
        "today": datetime.now(timezone.utc).date().isoformat(),
    }


@app.get("/stream")
async def stream(request: Request) -> StreamingResponse:
    queue = await broadcaster.subscribe()

    async def event_generator():
        # Bootstrap: status, then recent clusters (alerts) and sightings.
        yield f"event: status\ndata: {json.dumps(_status_payload())}\n\n"
        for cluster in poller.recent_clusters[-50:]:
            yield f"event: cluster\ndata: {json.dumps(cluster)}\n\n"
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
