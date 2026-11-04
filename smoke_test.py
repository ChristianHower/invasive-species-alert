"""In-process smoke test of the web layer.

Exercises the real FastAPI routes without binding a network port:
  1. GET /              -> the bare-bones HTML page renders
  2. GET /healthz       -> status JSON
  3. GET /test-alert    -> cluster alert dispatches through the pipeline
  4. GET /stream        -> SSE stream emits bootstrap status + cluster + sighting
"""
import asyncio

from fastapi.testclient import TestClient

import app.main as m


def main() -> None:
    # Keep the test hermetic: neutralize the background poller so startup does
    # not depend on a live network call. The web layer is what we test here;
    # the live iNaturalist fetch + clustering are verified separately.
    async def _noop():
        return None

    m.poller.start = lambda: None          # type: ignore[assignment]
    m.poller.stop = _noop                  # type: ignore[assignment]

    # Seed one recent cluster + one sighting so the SSE bootstrap has content.
    m.poller.recent_clusters.append(
        {
            "taxon_id": 324726,
            "taxon_name": "Spotted Lanternfly",
            "observed_species": "Spotted Lanternfly",
            "count": 3,
            "window_days": 7,
            "radius_km": 10,
            "center_lat": 40.2732,
            "center_lng": -76.8867,
            "place_guess": "Harrisburg, PA, US",
            "first_observed": "2026-10-21",
            "last_observed": "2026-10-27",
            "observation_ids": [1, 2, 3],
            "observation_urls": ["https://www.inaturalist.org/observations/1"],
            "detected_at": "2026-10-27T20:00:00+00:00",
        }
    )
    m.poller.recent_sightings.append(
        {
            "observation_id": 9,
            "taxon_id": 324726,
            "taxon_name": "Spotted Lanternfly",
            "observed_species": "Spotted Lanternfly",
            "place_guess": "Philadelphia, PA, US",
            "latitude": 39.95,
            "longitude": -75.16,
            "observed_on": "2026-10-27",
            "created_at": "2026-10-27T19:00:00+00:00",
            "observer": "someone",
            "url": "https://www.inaturalist.org/observations/9",
        }
    )
    m.poller.total_alerts = 1
    m.poller.total_sightings = 1
    m.poller.last_poll_at = "2026-10-27T20:00:05+00:00"

    with TestClient(m.app) as client:
        # 1. HTML page
        r = client.get("/")
        assert r.status_code == 200, r.status_code
        assert "Invasive Species Early Warning" in r.text
        assert "EventSource('/stream')" in r.text
        assert "cluster" in r.text and "sighting" in r.text
        print("PASS  GET /            -> page renders (cluster + sighting styling)")

        # 2. health
        r = client.get("/healthz")
        assert r.status_code == 200, r.status_code
        body = r.json()
        assert body["status"] == "ok"
        assert "observations_in_window" in body
        print(f"PASS  GET /healthz     -> {body}")

        # 3. test-alert fires a cluster through the real pipeline
        before = m.poller.total_alerts
        r = client.get("/test-alert")
        assert r.status_code == 200, r.status_code
        assert r.json()["dispatched"] is True
        assert m.poller.total_alerts == before + 1
        print("PASS  GET /test-alert  -> cluster dispatched through pipeline")

        # 4. SSE stream bootstrap — drive the generator directly (deterministic).
        from starlette.requests import Request as StarletteRequest

        async def _fake_receive():
            return {"type": "http.request"}

        scope = {
            "type": "http", "method": "GET", "path": "/stream",
            "headers": [], "query_string": b"",
        }
        req = StarletteRequest(scope, receive=_fake_receive)

        async def read_bootstrap():
            resp = await m.stream(req)
            gen = resp.body_iterator
            collected = ""
            # Drain bootstrap events until we've seen all three kinds, or we
            # exhaust the buffered bootstrap (guard with a max iteration count).
            for _ in range(20):
                chunk = await gen.__anext__()
                collected += chunk.decode() if isinstance(chunk, bytes) else chunk
                if (
                    "event: status" in collected
                    and "event: cluster" in collected
                    and "event: sighting" in collected
                ):
                    break
            await gen.aclose()
            return collected

        collected = asyncio.run(read_bootstrap())
        assert "event: status" in collected, collected
        assert "event: cluster" in collected, collected
        assert "event: sighting" in collected, collected
        assert "Spotted Lanternfly" in collected
        print("PASS  GET /stream      -> status + cluster + sighting events received")

    print("\nALL SMOKE TESTS PASSED")


if __name__ == "__main__":
    import os
    import sys

    main()
    sys.stdout.flush()
    os._exit(0)
