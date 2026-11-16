from __future__ import annotations

import pytest

from app.config import load_config


def test_defaults(write_config):
    cfg = load_config(write_config("place_id: 31\n"))
    assert cfg.place_id == 31
    assert cfg.poll_interval_seconds == 900
    assert cfg.discovery.recent_window_days == 14
    assert cfg.discovery.spread_lookback_days == 56
    assert cfg.discovery.novelty_max_records == 25
    assert cfg.discovery.graduation_quiet_days == 90
    assert cfg.spread.alert_threshold == 2.0
    assert cfg.spread.min_observers_for_growth == 3
    assert cfg.alert_rules.window_days == 14
    assert (cfg.default_town, cfg.default_state, cfg.default_radius_mi) == ("Columbus", "OH", 50.0)


def test_place_id_required(write_config):
    with pytest.raises(ValueError, match="place_id"):
        load_config(write_config("area_name: x\n"))


def test_threat_list_path_resolved_relative_to_config(write_config, tmp_path):
    cfg = load_config(write_config("place_id: 31\nthreat_list_path: tl.yaml\n"))
    assert cfg.threat_list_path == str(tmp_path / "tl.yaml")


def test_legacy_taxa_and_window_alias(write_config, capsys):
    cfg = load_config(write_config(
        "place_id: 31\ntaxa:\n  - {id: 1, name: A}\n"
        "alert_rules: {window_days: 9}\nbounding_box: {swlat: 1, swlng: 1, nelat: 2, nelng: 2}\n"))
    assert [t.id for t in cfg.legacy_taxa] == [1]
    assert cfg.discovery.recent_window_days == 9
    out = capsys.readouterr().out
    assert "deprecated" in out and "taxa" in out and "bounding_box" in out
