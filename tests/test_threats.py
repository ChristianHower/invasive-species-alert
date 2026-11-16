from __future__ import annotations

import asyncio

from app.config import Taxon
from app.threats import ThreatEntry, ThreatIndex, load_threat_list, validate_threat_list


def test_match_exact_and_ancestor():
    idx = ThreatIndex([ThreatEntry(12345, "Genus"), ThreatEntry(324726, "Species")])
    assert idx.match(324726, [1, 2]).id == 324726
    assert idx.match(999, [5, 12345]).id == 12345
    assert idx.match(999, [5]) is None


def test_load_file_plus_legacy_dedup(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text('- {id: 1, name: "A", source: "x"}\n')
    idx = load_threat_list(str(p), [Taxon(1, "old"), Taxon(2, "B")])
    by_id = {e.id: e for e in idx.entries}
    assert set(by_id) == {1, 2}
    assert by_id[1].name == "A"
    assert by_id[2].source == "config.yaml taxa (deprecated)"


def test_missing_file_gives_empty_index_with_warning(tmp_path, capsys):
    idx = load_threat_list(str(tmp_path / "nope.yaml"))
    assert len(idx) == 0
    assert "[threats] WARNING" in capsys.readouterr().out


def test_validate_flags_name_mismatch():
    name = "Emerald Ash Borer (Agrilus planipennis)"
    idx = ThreatIndex([ThreatEntry(53547, name), ThreatEntry(70057, name)])
    names = {53547: "Ulmus americana", 70057: "Agrilus planipennis"}

    async def fetch(i):
        return {"name": names[i]}

    warnings = asyncio.run(validate_threat_list(idx, fetch))
    assert len(warnings) == 1
    assert "53547" in warnings[0] and "Ulmus americana" in warnings[0]


def test_validate_flags_unknown_taxon():
    idx = ThreatIndex([ThreatEntry(1, "X (Y)")])

    async def fetch(i):
        return None

    warnings = asyncio.run(validate_threat_list(idx, fetch))
    assert len(warnings) == 1 and "not found" in warnings[0]
