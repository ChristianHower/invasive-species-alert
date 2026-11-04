"""Configuration loading and typed access.

The whole point of this project (per the design) is that a non-technical
user only ever edits ``config.yaml``. This module reads that file once at
startup and exposes a small typed object the rest of the app uses.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

import yaml


@dataclass
class Taxon:
    id: int
    name: str


@dataclass
class BoundingBox:
    swlat: float
    swlng: float
    nelat: float
    nelng: float


@dataclass
class EmailConfig:
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    use_tls: bool = True
    username: str = ""
    password: str = ""
    from_address: str = ""
    recipients: List[str] = field(default_factory=list)


@dataclass
class AlertRules:
    min_occurrences: int = 3
    window_days: int = 7
    cluster_radius_km: float = 10.0
    cooldown_hours: float = 24.0


@dataclass
class Config:
    poll_interval_seconds: int
    bounding_box: BoundingBox
    area_name: str
    taxa: List[Taxon]
    per_page: int
    alert_rules: AlertRules
    email: EmailConfig

    @property
    def taxon_ids(self) -> List[int]:
        return [t.id for t in self.taxa]

    def taxon_name(self, taxon_id: int) -> str:
        for t in self.taxa:
            if t.id == taxon_id:
                return t.name
        return f"taxon {taxon_id}"


def _default_config_path() -> str:
    # config.yaml lives at the project root, one level above this package.
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "config.yaml")


def load_config(path: str | None = None) -> Config:
    path = path or os.environ.get("CONFIG_PATH") or _default_config_path()
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    bb = raw.get("bounding_box", {})
    bounding_box = BoundingBox(
        swlat=float(bb["swlat"]),
        swlng=float(bb["swlng"]),
        nelat=float(bb["nelat"]),
        nelng=float(bb["nelng"]),
    )

    taxa = [Taxon(id=int(t["id"]), name=str(t["name"])) for t in raw.get("taxa", [])]
    if not taxa:
        raise ValueError("config.yaml must list at least one taxon under 'taxa'")

    email_raw = raw.get("email", {}) or {}
    email = EmailConfig(
        enabled=bool(email_raw.get("enabled", False)),
        smtp_host=str(email_raw.get("smtp_host", "")),
        smtp_port=int(email_raw.get("smtp_port", 587)),
        use_tls=bool(email_raw.get("use_tls", True)),
        username=str(email_raw.get("username", "")),
        password=str(email_raw.get("password", "")),
        from_address=str(email_raw.get("from_address", "")),
        recipients=list(email_raw.get("recipients", []) or []),
    )

    rules_raw = raw.get("alert_rules", {}) or {}
    alert_rules = AlertRules(
        min_occurrences=int(rules_raw.get("min_occurrences", 3)),
        window_days=int(rules_raw.get("window_days", 7)),
        cluster_radius_km=float(rules_raw.get("cluster_radius_km", 10.0)),
        cooldown_hours=float(rules_raw.get("cooldown_hours", 24.0)),
    )

    return Config(
        poll_interval_seconds=int(raw.get("poll_interval_seconds", 300)),
        bounding_box=bounding_box,
        area_name=str(raw.get("area_name", "the monitored area")),
        taxa=taxa,
        per_page=int(raw.get("per_page", 50)),
        alert_rules=alert_rules,
        email=email,
    )
