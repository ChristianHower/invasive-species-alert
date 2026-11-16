"""Live check: run one discovery cycle against the real iNaturalist API.

Makes read-only GET requests (throttled to >=1s apart), uses a throwaway
store so the run is a cold start, and prints the ranked assessments.
Exits non-zero if the result fails the sanity checks below.

    .venv/bin/python -m scripts.live_check
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

from app.config import load_config
from app.inaturalist import INatClient
from app.notifiers import ConsoleNotifier
from app.poller import Poller
from app.state import ObservationStore
from app.threats import load_threat_list

MUST_BE_THREAT = "Lycorma delicatula"
MUST_BE_ABSENT = ("Apis mellifera", "Taraxacum officinale", "Passer domesticus")


async def run() -> int:
    cfg = load_config()
    threats = load_threat_list(cfg.threat_list_path, cfg.legacy_taxa)
    client = INatClient()
    with tempfile.TemporaryDirectory() as tmp:
        store = ObservationStore(
            path=os.path.join(tmp, "store.json"),
            retention_days=cfg.discovery.spread_lookback_days,
        )
        poller = Poller(cfg, store, [ConsoleNotifier()], client, threats)
        try:
            await poller.run_cycle()
        finally:
            await client.aclose()

    failures = []
    if poller.last_poll_error:
        failures.append(f"poll error: {poller.last_poll_error}")

    assessments = poller.assessments
    print(f"\n--- {len(assessments)} ranked assessments ---")
    for a in assessments:
        print(
            f"[{a.track.upper()}] [{a.priority}] {a.scientific_name} "
            f"— {a.reason} — {a.spread_score:.2f}"
        )

    by_name = {a.scientific_name: a for a in assessments}
    lf = by_name.get(MUST_BE_THREAT)
    if lf is None or lf.track != "threat":
        failures.append(f"{MUST_BE_THREAT} missing or not on the threat track")
    for name in MUST_BE_ABSENT:
        if name in by_name:
            failures.append(f"{name} should not be listed")
    for a in assessments:
        if a.priority == "ALERT" and "new area" in a.reason:
            failures.append(f"cold start produced new-area alert: {a.scientific_name}")

    n_threat = sum(1 for a in assessments if a.track == "threat")
    n_new = sum(1 for a in assessments if a.track == "new")
    print(f"\ncounts: threat={n_threat} new={n_new}")
    print(f"lanternfly: {'present on threat track' if lf and lf.track == 'threat' else 'MISSING'}")
    if failures:
        print("\nFAILED:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
