"""Configuration loading and typed access.

The whole point of this project (per the design) is that a non-technical
user only ever edits ``config.yaml``. This module reads that file once at
startup and exposes a small typed object the rest of the app uses.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional

import yaml


@dataclass
class Taxon:
    id: int
    name: str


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
class Discovery:
    recent_window_days: int = 14
    spread_lookback_days: int = 56
    novelty_max_records: int = 25
    graduation_quiet_days: int = 90
    baseline_refresh_hours: float = 24.0


@dataclass
class Spread:
    cell_km: float = 10.0
    weight_new_cells: float = 1.0
    weight_observer_growth: float = 2.0
    weight_cluster: float = 1.0
    alert_threshold: float = 2.0
    min_observers_for_growth: int = 3


@dataclass
class AlertRules:
    min_occurrences: int = 3
    window_days: int = 14
    cluster_radius_km: float = 10.0
    cooldown_hours: float = 24.0


@dataclass
class Config:
    poll_interval_seconds: int
    place_id: int
    area_name: str
    threat_list_path: str
    default_town: str
    default_state: str
    default_radius_mi: float
    discovery: Discovery
    spread: Spread
    alert_rules: AlertRules
    email: EmailConfig
    legacy_taxa: List[Taxon]


def _default_config_path() -> str:
    # config.yaml lives at the project root, one level above this package.
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "config.yaml")


def _deprecated(msg: str) -> None:
    print(f"[config] deprecated: {msg}", flush=True)


def load_config(path: Optional[str] = None) -> Config:
    path = path or os.environ.get("CONFIG_PATH") or _default_config_path()
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    if raw.get("place_id") is None:
        raise ValueError("config.yaml must set place_id (iNaturalist place id)")
    place_id = int(raw["place_id"])

    legacy_taxa: List[Taxon] = []
    if "taxa" in raw:
        _deprecated("'taxa' is replaced by threat_list.yaml; loading entries as extra threats")
        legacy_taxa = [Taxon(id=int(t["id"]), name=str(t["name"])) for t in raw.get("taxa") or []]
    if "per_page" in raw:
        _deprecated("'per_page' is ignored (page sizes are fixed)")
    if "bounding_box" in raw:
        _deprecated("'bounding_box' is ignored (the region is place_id)")

    base_dir = os.path.dirname(os.path.abspath(path))
    threat_list_path = str(raw.get("threat_list_path", "threat_list.yaml"))
    if not os.path.isabs(threat_list_path):
        threat_list_path = os.path.join(base_dir, threat_list_path)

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
    disc_raw = raw.get("discovery", {}) or {}
    if "window_days" in rules_raw:
        _deprecated("'alert_rules.window_days' is superseded by discovery.recent_window_days")
    window_days = int(disc_raw.get("recent_window_days", rules_raw.get("window_days", 14)))
    discovery = Discovery(
        recent_window_days=window_days,
        spread_lookback_days=int(disc_raw.get("spread_lookback_days", 56)),
        novelty_max_records=int(disc_raw.get("novelty_max_records", 25)),
        graduation_quiet_days=int(disc_raw.get("graduation_quiet_days", 90)),
        baseline_refresh_hours=float(disc_raw.get("baseline_refresh_hours", 24.0)),
    )

    spread_raw = raw.get("spread", {}) or {}
    spread = Spread(
        cell_km=float(spread_raw.get("cell_km", 10.0)),
        weight_new_cells=float(spread_raw.get("weight_new_cells", 1.0)),
        weight_observer_growth=float(spread_raw.get("weight_observer_growth", 2.0)),
        weight_cluster=float(spread_raw.get("weight_cluster", 1.0)),
        alert_threshold=float(spread_raw.get("alert_threshold", 2.0)),
        min_observers_for_growth=int(spread_raw.get("min_observers_for_growth", 3)),
    )

    alert_rules = AlertRules(
        min_occurrences=int(rules_raw.get("min_occurrences", 3)),
        window_days=discovery.recent_window_days,
        cluster_radius_km=float(rules_raw.get("cluster_radius_km", 10.0)),
        cooldown_hours=float(rules_raw.get("cooldown_hours", 24.0)),
    )

    return Config(
        poll_interval_seconds=int(raw.get("poll_interval_seconds", 900)),
        place_id=place_id,
        area_name=str(raw.get("area_name", "the monitored area")),
        threat_list_path=threat_list_path,
        default_town=str(raw.get("default_town", "Columbus")),
        default_state=str(raw.get("default_state", "OH")),
        default_radius_mi=float(raw.get("default_radius_mi", 50)),
        discovery=discovery,
        spread=spread,
        alert_rules=alert_rules,
        email=email,
        legacy_taxa=legacy_taxa,
    )
