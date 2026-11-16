from __future__ import annotations

import pytest


@pytest.fixture
def write_config(tmp_path):
    def _write(text: str) -> str:
        p = tmp_path / "config.yaml"
        p.write_text(text, encoding="utf-8")
        return str(p)

    return _write
