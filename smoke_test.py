"""In-process smoke test of the web layer.

Exercises the real FastAPI routes without binding a network port:
  1. GET /                 -> the bare-bones HTML page renders
  2. GET /healthz          -> status JSON
  3. GET /stream           -> SSE stream emits a bootstrap status + a threat

We pre-seed one recent threat into the poller so the stream has something to
emit immediately (otherwise we'd wait a full poll interval for live data).
"""
import asyncio

from fastapi.testclient import TestClient

import app.main as m


def main() -> None:
    # Keep the test hermetic: neutralize the background poller so startup does
    # not depend on a live network call. We are testing the web layer here;
    # the live iNaturalist fetch was already verified separately.
    async def _noop():
        return None

    m.poller.start = lambda: None  # type: ignore[assignment]
    m.poller.stop = _noop          # type: ignore[assignment]

    # Seed a fake recent threat so the SSE bootstrap has a 'threat' event.
    m.poller.recent.append(
        {
            "observation_id": 999999,
            "taxon_id": 324726,
            "taxon_name": "Spotted Lanternfly (Lycorma delicatula)",
            "observed_species": "Spotted Lanternfly",
            "place_guess": "Test St, Philadelphia, PA, US",
            "latitude": 39.95,
            "longitude": -75.16,
            "observed_on": "2026-10-27",
            "created_at": "2026-10-27T20:00:00-04:00",
            "observer": "smoketest",
            "url": "https://www.inaturalist.org/observations/999999",
        }
    )
    m.poller.total_alerts = 1
    m.poller.last_poll_at = "2026-10-27T20:00:05-04:00"

    with TestClient(m.app) as client:
        # 1. HTML page
        r = client.get("/")
        assert r.status_code == 200, r.status_code
        assert "Invasive Species Early Warning" in r.text
        assert "EventSource('/stream')" in r.text
        print("PASS  GET /            -> page renders")

        # 2. health
        r = client.get("/healthz")
        assert r.status_code == 200, r.status_code
        body = r.json()
        assert body["status"] == "ok"
        print(f"PASS  GET /healthz     -> {body}")

        # 3. SSE stream bootstrap — drive the async generator directly so the
        # test is deterministic and never blocks on the heartbeat loop.
        from starlette.requests import Request as StarletteRequest

        async def _fake_receive():
            # Report the client as still connected for the bootstrap phase.
            return {"type": "http.request"}

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/stream",
            "headers": [],
            "query_string": b"",
        }
        req = StarletteRequest(scope, receive=_fake_receive)

        async def read_bootstrap():
            resp = await m.stream(req)
            gen = resp.body_iterator
            events = []
            # First two yields are the bootstrap: status, then the one threat.
            events.append(await gen.__anext__())
            events.append(await gen.__anext__())
            await gen.aclose()
            return "".join(
                e.decode() if isinstance(e, bytes) else e for e in events
            )

        collected = asyncio.run(read_bootstrap())
        assert "event: status" in collected, collected
        assert "event: threat" in collected, collected
        assert "Spotted Lanternfly" in collected, collected
        assert "999999" in collected, collected
        print("PASS  GET /stream      -> status + threat events received")

    print("\nALL SMOKE TESTS PASSED")


if __name__ == "__main__":
    import os
    import sys

    main()
    sys.stdout.flush()
    # The TestClient lifespan starts the real background poller; its 300s
    # sleep would otherwise keep the process alive. We've verified everything,
    # so exit immediately.
    os._exit(0)
