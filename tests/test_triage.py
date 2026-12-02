from __future__ import annotations

import pytest

from app.triage import TriageStore


def test_roundtrip_and_persistence(tmp_path):
    path = str(tmp_path / "triage.json")
    t = TriageStore(path=path)
    assert t.get(1) == ""
    assert t.set(1, "starred") == "starred"
    assert t.set(2, "dismissed") == "dismissed"
    again = TriageStore(path=path)
    assert again.all() == {1: "starred", 2: "dismissed"}
    again.set(1, "none")
    assert TriageStore(path=path).get(1) == ""


def test_rejects_unknown_status(tmp_path):
    with pytest.raises(ValueError):
        TriageStore(path=str(tmp_path / "t.json")).set(1, "maybe")


def test_corrupt_file_starts_empty(tmp_path):
    p = tmp_path / "t.json"
    p.write_text("{not json", encoding="utf-8")
    assert TriageStore(path=str(p)).all() == {}
