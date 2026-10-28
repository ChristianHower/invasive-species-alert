"""Simple normalized data shapes used across the app."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional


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
