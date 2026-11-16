from __future__ import annotations

import asyncio
from typing import Callable, List

import httpx
import pytest

from app.inaturalist import INatClient, parse_observation
from tests.fixtures import inat as fx

REGION = {"place_id": 31}


class Harness:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response], advance: bool = False, **kw):
        self.requests: List[httpx.Request] = []
        self.sleeps: List[float] = []
        self.now = 0.0
        self.advance = advance

        def wrapped(req: httpx.Request) -> httpx.Response:
            self.requests.append(req)
            return handler(req)

        async def fake_sleep(d: float) -> None:
            self.sleeps.append(d)
            if self.advance:
                self.now += d

        self.client = INatClient(
            transport=httpx.MockTransport(wrapped),
            sleep=fake_sleep,
            clock=lambda: self.now,
            **kw,
        )

    def params(self, i: int) -> dict:
        return dict(self.requests[i].url.params)


def test_species_counts_paginates():
    def handler(req):
        page = int(req.url.params["page"])
        n = 500 if page == 1 else 250
        base = 0 if page == 1 else 500
        res = [fx.species_count(base + i + 1) for i in range(n)]
        return httpx.Response(200, json=fx.species_counts_page(res, 750, page))

    h = Harness(handler)
    out = asyncio.run(h.client.fetch_introduced_species_counts(REGION, "2026-11-01"))
    assert len(out) == 750
    assert len(h.requests) == 2
    p = h.params(0)
    assert p["introduced"] == "true" and p["captive"] == "false"
    assert p["per_page"] == "500" and p["place_id"] == "31" and p["d1"] == "2026-11-01"
    assert h.params(1)["page"] == "2"
    assert out[0].recent_count == 5 and out[0].taxon_id == 1


def test_counts_for_taxa_batches_and_zero_fills():
    def handler(req):
        ids = [int(i) for i in req.url.params["taxon_id"].split(",")]
        res = [fx.species_count(i, count=3) for i in ids if i % 2 == 0]
        return httpx.Response(200, json=fx.species_counts_page(res, len(res)))

    h = Harness(handler)
    out = asyncio.run(h.client.fetch_counts_for_taxa(REGION, list(range(1, 151))))
    assert len(h.requests) == 2
    assert len(h.params(0)["taxon_id"].split(",")) == 100
    assert len(h.params(1)["taxon_id"].split(",")) == 50
    assert "d1" not in h.params(0)
    assert h.params(0)["captive"] == "false"
    assert out[2] == 3 and out[1] == 0 and len(out) == 150

    asyncio.run(h.client.fetch_counts_for_taxa(REGION, [2], d1="2026-10-01"))
    assert h.params(2)["d1"] == "2026-10-01"


def test_observations_id_below_paging():
    pages = [
        [fx.observation(i) for i in range(407, 207, -1)],
        [fx.observation(i) for i in range(207, 7, -1)],
        [fx.observation(i) for i in range(7, 0, -1)],
    ]

    def handler(req):
        idx = len(h.requests) - 1
        return httpx.Response(200, json=fx.observations_page(pages[idx]))

    h = Harness(handler)
    threats, records = asyncio.run(h.client.fetch_observations_for_taxa(REGION, [100], "2026-11-01"))
    assert len(h.requests) == 3
    assert len(threats) == 407 and len(records) == 407
    assert "id_below" not in h.params(0)
    assert h.params(1)["id_below"] == "208"
    assert h.params(2)["id_below"] == "8"
    p = h.params(0)
    assert p["geo"] == "true" and p["captive"] == "false"
    assert p["order_by"] == "id" and p["order"] == "desc" and p["per_page"] == "200"
    assert p["place_id"] == "31"


def test_observation_page_cap_drops_oldest(capsys):
    def handler(req):
        start = 10000 - len(h.requests) * 200
        return httpx.Response(
            200, json=fx.observations_page([fx.observation(start - i) for i in range(200)], 9999)
        )

    h = Harness(handler)
    threats, _ = asyncio.run(
        h.client.fetch_observations_for_taxa(REGION, [100], "2026-11-01", max_pages=2)
    )
    assert len(h.requests) == 2
    assert len(threats) == 400
    assert max(t.observation_id for t in threats) == 9800  # newest kept
    assert h.params(1)["id_below"] == "9601"
    assert "page cap" in capsys.readouterr().out


def test_total_observations():
    h = Harness(lambda r: httpx.Response(200, json={"total_results": 1234, "results": []}))
    n = asyncio.run(h.client.fetch_total_observations(REGION, "2026-10-01", "2026-10-31"))
    assert n == 1234
    p = h.params(0)
    assert p["per_page"] == "0" and p["captive"] == "false"
    assert p["d1"] == "2026-10-01" and p["d2"] == "2026-10-31"


def test_fetch_taxon():
    def handler(req):
        if req.url.path.endswith("/taxa/5"):
            return httpx.Response(200, json={"results": [fx.taxon(5)]})
        if req.url.path.endswith("/taxa/6"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={})

    h = Harness(handler)
    assert asyncio.run(h.client.fetch_taxon(5))["id"] == 5
    assert asyncio.run(h.client.fetch_taxon(6)) is None
    assert asyncio.run(h.client.fetch_taxon(7)) is None


def test_throttle_spacing():
    h = Harness(lambda r: httpx.Response(200, json={"total_results": 0, "results": []}))

    async def run():
        await h.client.get_json("/observations", {})
        assert h.sleeps == []
        await h.client.get_json("/observations", {})

    asyncio.run(run())
    assert len(h.sleeps) == 1
    assert h.sleeps[0] == pytest.approx(1.0)


def test_throttle_across_concurrent_callers():
    h = Harness(lambda r: httpx.Response(200, json={"results": []}), advance=True)

    async def run():
        await asyncio.gather(*(h.client.get_json("/x", {}) for _ in range(3)))

    asyncio.run(run())
    assert h.sleeps == [pytest.approx(1.0), pytest.approx(1.0)]


def test_retries_on_429_then_succeeds():
    codes = iter([429, 503, 200])

    def handler(req):
        return httpx.Response(next(codes), json={"ok": True})

    h = Harness(handler, advance=True)
    out = asyncio.run(h.client.get_json("/x", {}))
    assert out == {"ok": True}
    assert h.sleeps == [2.0, 4.0]
    assert len(h.requests) == 3


def test_retries_exhausted_raises():
    h = Harness(lambda r: httpx.Response(500, json={}), advance=True)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(h.client.get_json("/x", {}))
    assert len(h.requests) == 4


def test_no_retry_on_404():
    h = Harness(lambda r: httpx.Response(404, json={}), advance=True)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(h.client.get_json("/x", {}))
    assert len(h.requests) == 1


def test_retries_on_transport_error():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"ok": 1})

    h = Harness(handler, advance=True)
    assert asyncio.run(h.client.get_json("/x", {})) == {"ok": 1}


def test_parse_observation_fields():
    obs = fx.observation(42, taxon_id=9, user_id=7, quality_grade="needs_id",
                         common="Spotted Lanternfly", name="Lycorma delicatula")
    threat, rec = parse_observation(obs)
    assert rec.user_id == 7 and rec.quality_grade == "needs_id"
    assert threat.quality_grade == "needs_id"
    assert threat.taxon_name == "Spotted Lanternfly"
    assert threat.observer == "bob"
    assert (rec.latitude, rec.longitude) == (40.0, -83.0)
    assert rec.window_ts == "2026-11-01T00:00:00+00:00"
    assert threat.url.endswith("/observations/42")

    threat, rec = parse_observation(fx.observation(43, location=None, name="Foo bar"))
    assert rec.latitude is None and rec.longitude is None
    assert threat.taxon_name == "Foo bar"
