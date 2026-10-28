"""FastAPI entry point.

Wires together config, the seen-store, notifiers, the background poller, and
a bare-bones web page that streams new-threat alerts via Server-Sent Events.

Run with:  uvicorn app.main:app --reload
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse

from .config import load_config
from .notifiers import ConsoleNotifier, EmailNotifier, SSEBroadcaster
from .poller import Poller
from .state import SeenStore

# --- shared singletons, populated on startup --------------------------------
cfg = load_config()
store = SeenStore()
broadcaster = SSEBroadcaster()
notifiers = [ConsoleNotifier(), broadcaster]
if cfg.email.enabled:
    notifiers.append(EmailNotifier(cfg.email))
poller = Poller(cfg, store, notifiers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    poller.start()
    print(
        f"[startup] watching {cfg.area_name} for "
        f"{len(cfg.taxa)} taxa every {cfg.poll_interval_seconds}s",
        flush=True,
    )
    try:
        yield
    finally:
        await poller.stop()


app = FastAPI(title="Invasive Species Early Warning", lifespan=lifespan)


PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Invasive Species Early Warning</title>
  <style>
    body { font-family: ui-monospace, Menlo, Consolas, monospace;
           margin: 1.5rem; line-height: 1.4; }
    #status { color: #555; margin-bottom: 1rem; }
    #log { white-space: pre-wrap; }
    .alert { padding: 0.2rem 0; border-bottom: 1px solid #eee; }
    .meta { color: #888; }
  </style>
</head>
<body>
  <h1>Invasive Species Early Warning</h1>
  <div id="status">connecting…</div>
  <div id="log"></div>
  <script>
    const log = document.getElementById('log');
    const status = document.getElementById('status');

    function addLine(text) {
      const div = document.createElement('div');
      div.className = 'alert';
      div.textContent = text;
      log.prepend(div);
    }

    const es = new EventSource('/stream');
    es.addEventListener('status', (e) => {
      const s = JSON.parse(e.data);
      status.textContent =
        'Watching ' + s.area_name + ' | taxa: ' + s.taxa_count +
        ' | last poll: ' + (s.last_poll_at || 'pending') +
        ' | alerts so far: ' + s.total_alerts +
        (s.last_poll_error ? ' | ERROR: ' + s.last_poll_error : '');
    });
    es.addEventListener('threat', (e) => {
      const t = JSON.parse(e.data);
      const loc = t.place_guess ||
        ((t.latitude != null && t.longitude != null)
          ? (t.latitude.toFixed(4) + ', ' + t.longitude.toFixed(4))
          : 'unknown location');
      addLine('[' + (t.created_at || '') + '] ' + t.observed_species +
              ' @ ' + loc + ' by ' + t.observer + '  ' + t.url);
    });
    es.onerror = () => { status.textContent = 'disconnected — retrying…'; };
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(PAGE)


@app.post("/test-alert")
@app.get("/test-alert")
async def test_alert() -> JSONResponse:
    """Inject a fake sighting through the real notifier pipeline.

    This proves the full path works: it goes through the same dispatch that a
    real iNaturalist observation uses (notifiers + SSE broadcast + the page's
    recent-threats buffer). Remove or ignore in production.
    """
    from datetime import datetime, timezone

    from .models import Threat

    now = datetime.now(timezone.utc).isoformat()
    threat = Threat(
        observation_id=0,
        taxon_id=cfg.taxa[0].id,
        taxon_name=cfg.taxa[0].name,
        observed_species="TEST — Spotted Lanternfly (synthetic alert)",
        place_guess="Test location, Pennsylvania, US",
        latitude=40.2732,
        longitude=-76.8867,
        observed_on=now[:10],
        created_at=now,
        observer="test-alert-endpoint",
        url="https://www.inaturalist.org/observations/0",
    )
    await poller._dispatch(threat)
    return JSONResponse({"dispatched": True, "threat": threat.to_dict()})


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "last_poll_at": poller.last_poll_at,
            "last_poll_error": poller.last_poll_error,
            "total_alerts": poller.total_alerts,
            "seen_observations": len(store),
            "connected_clients": broadcaster.client_count,
        }
    )


def _status_payload() -> dict:
    return {
        "area_name": cfg.area_name,
        "taxa_count": len(cfg.taxa),
        "last_poll_at": poller.last_poll_at,
        "last_poll_error": poller.last_poll_error,
        "total_alerts": poller.total_alerts,
    }


@app.get("/stream")
async def stream(request: Request) -> StreamingResponse:
    queue = await broadcaster.subscribe()

    async def event_generator():
        # Bootstrap the page: current status + any recent threats.
        yield f"event: status\ndata: {json.dumps(_status_payload())}\n\n"
        for threat in poller.recent[-50:]:
            yield f"event: threat\ndata: {json.dumps(threat)}\n\n"

        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: threat\ndata: {payload}\n\n"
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
