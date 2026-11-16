from __future__ import annotations

from app.clustering import _cluster_key, cell_key


def test_cell_key_matches_cluster_key():
    assert _cluster_key(5, 40.0, -82.9, 10) == "5:" + cell_key(40.0, -82.9, 10)


def test_cell_key_proximity():
    assert cell_key(40.0, -82.9, 10) == cell_key(40.009, -82.9, 10)
    assert cell_key(40.0, -82.9, 10) != cell_key(40.27, -82.9, 10)
