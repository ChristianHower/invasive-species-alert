"""Simple normalized data shapes used across the app."""
from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import List, Optional


@dataclass
class Threat:
    """A single new invasive-species observation worth alerting on.

    This is a flattened, UI-friendly view of an iNaturalist observation.
    """

    observation_id: int
    taxon_id: int
    taxon_name: str          # name from our config (what we were watching for)
    observed_species: str    # species name as recorded on iNaturalist
    place_guess: str         # human-readable location text from iNaturalist
    latitude: Optional[float]
    longitude: Optional[float]
    observed_on: str         # date string as given by iNaturalist (may be "")
    created_at: str          # when it was logged to iNaturalist
    observer: str            # observer login/name
    url: str                 # link to the observation page
    quality_grade: str = ""
    track: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def summary_line(self) -> str:
        """One-line plain-text summary for the web page / email body."""
        loc = self.place_guess or (
            f"{self.latitude:.4f}, {self.longitude:.4f}"
            if self.latitude is not None and self.longitude is not None
            else "unknown location"
        )
        return (
            f"{self.observed_species} seen at {loc} "
            f"(observed {self.observed_on or 'date unknown'}, "
            f"logged {self.created_at}) by {self.observer} — {self.url}"
        )


@dataclass
class ClusterAlert:
    """A spatial cluster of sightings that crossed the alert threshold.

    This is the thing that actually constitutes an "alert" under Option B:
    enough sightings of one species close together within the time window.
    """

    taxon_id: int
    taxon_name: str
    observed_species: str
    count: int                       # how many sightings in the cluster
    window_days: int                 # the window the count applies to
    radius_km: float                 # the radius the cluster fits within
    center_lat: float                # centroid of the cluster
    center_lng: float
    place_guess: str                 # representative location text
    first_observed: str              # earliest observed_on in the cluster
    last_observed: str               # latest observed_on in the cluster
    observation_ids: List[int] = field(default_factory=list)
    observation_urls: List[str] = field(default_factory=list)
    detected_at: str = ""            # when we raised this alert (ISO)
    # Per-member detail for the page's dropdown, newest first:
    # [{observation_id, url, observed_on, place_guess, quality_grade}]
    observations: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def summary_line(self) -> str:
        return (
            f"CLUSTER: {self.count} {self.observed_species} sightings within "
            f"{self.radius_km:g} km near {self.place_guess or f'{self.center_lat:.4f}, {self.center_lng:.4f}'} "
            f"in the last {self.window_days} days "
            f"(first {self.first_observed or '?'}, latest {self.last_observed or '?'}). "
            f"Map: https://www.google.com/maps?q={self.center_lat:.5f},{self.center_lng:.5f}"
        )


@dataclass
class SpeciesAssessment:
    """Per-species verdict produced by the discovery/spread pipeline."""

    taxon_id: int
    scientific_name: str
    common_name: str
    track: str                 # "threat" | "new"
    priority: str              # "ALERT" | "WATCH"
    reason: str                # human-readable explanation
    recent_count: int          # observations in current window
    all_time_count: int        # all-time observations in the place
    new_cells: int
    cells_current: int
    observers_current: int
    observers_prior: int
    observer_growth: float
    has_cluster: bool
    spread_score: float
    confirmed_count: int       # research-grade obs in current window
    unconfirmed_count: int     # needs_id + casual in current window
    threat_source: str         # threat-list "source" text, "" for new track
    latest_observation_url: str
    center_lat: Optional[float]  # centroid of current-window sightings
    center_lng: Optional[float]
    assessed_at: str           # ISO timestamp

    def to_dict(self) -> dict:
        return asdict(self)
