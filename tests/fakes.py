from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from app.inaturalist import SpeciesCount, parse_observation
from app.models import SpeciesAssessment, Threat
from app.state import ObservationRecord


def raw_obs(oid, taxon_id, lat, lng, observed_on, user_id=1, quality="research"):
    return {
        "id": oid,
        "taxon": {"id": taxon_id, "name": f"Sci {taxon_id}", "preferred_common_name": f"Com {taxon_id}"},
        "location": f"{lat},{lng}",
        "observed_on": observed_on,
        "created_at": f"{observed_on}T08:00:00+00:00",
        "user": {"id": user_id, "login": f"user{user_id}"},
        "quality_grade": quality,
    }


class FakeClient:
    """Canned stand-in for INatClient; all fields are mutable between cycles."""

    def __init__(self) -> None:
        self.candidates: List[SpeciesCount] = []
        self.all_time: Dict[int, int] = {}
        self.lookback: Dict[int, int] = {}
        self.observations: List[dict] = []  # raw iNat observation dicts
        self.total = 100
        self.fail: Optional[Exception] = None
        self.observed_taxa: List[int] = []
        self.taxon_calls: List[int] = []

    async def fetch_introduced_species_counts(self, region, d1):
        if self.fail:
            raise self.fail
        return list(self.candidates)

    async def fetch_counts_for_taxa(self, region, taxon_ids, d1=None):
        src = self.lookback if d1 else self.all_time
        return {int(t): src.get(int(t), 0) for t in taxon_ids}

    async def fetch_observations_for_taxa(
        self, region, taxon_ids, d1, max_pages=20
    ) -> Tuple[List[Threat], List[ObservationRecord]]:
        self.observed_taxa.extend(taxon_ids)
        threats: List[Threat] = []
        records: List[ObservationRecord] = []
        for raw in sorted(self.observations, key=lambda o: o["id"]):
            if raw["taxon"]["id"] in taxon_ids:
                t, r = parse_observation(raw)
                threats.append(t)
                records.append(r)
        return threats, records

    async def fetch_total_observations(self, region, d1, d2):
        return self.total

    async def fetch_taxon(self, taxon_id):
        self.taxon_calls.append(taxon_id)
        return None


class RecordingNotifier:
    def __init__(self) -> None:
        self.sightings: List[Threat] = []
        self.alerts: List[SpeciesAssessment] = []
        self.assessments: List[List[SpeciesAssessment]] = []

    async def notify_sighting(self, threat):
        self.sightings.append(threat)

    async def notify_alert(self, a):
        self.alerts.append(a)

    async def notify_assessments(self, assessments):
        self.assessments.append(list(assessments))
