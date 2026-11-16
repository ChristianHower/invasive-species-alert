"""Builders for raw iNaturalist API JSON used in tests."""
from __future__ import annotations

from typing import List, Optional


def taxon(taxon_id: int, name: str = "Genus species", common: Optional[str] = None,
          rank: str = "species", ancestors: Optional[List[int]] = None) -> dict:
    t = {"id": taxon_id, "name": name, "rank": rank,
         "ancestor_ids": ancestors if ancestors is not None else [1, 2, taxon_id]}
    if common:
        t["preferred_common_name"] = common
    return t


def species_count(taxon_id: int, count: int = 5, **kw) -> dict:
    return {"count": count, "taxon": taxon(taxon_id, **kw)}


def species_counts_page(results: List[dict], total: int, page: int = 1, per_page: int = 500) -> dict:
    return {"total_results": total, "page": page, "per_page": per_page, "results": results}


def observation(obs_id: int, taxon_id: int = 100, location: Optional[str] = "40.0,-83.0",
                user_id: int = 7, login: str = "bob", quality_grade: str = "research",
                observed_on: str = "2026-11-01", created_at: str = "2026-11-02T10:00:00+00:00",
                common: Optional[str] = None, name: str = "Genus species",
                place_guess: str = "Columbus, OH") -> dict:
    return {
        "id": obs_id,
        "quality_grade": quality_grade,
        "observed_on": observed_on,
        "created_at": created_at,
        "location": location,
        "user": {"id": user_id, "login": login},
        "taxon": taxon(taxon_id, name=name, common=common),
        "place_guess": place_guess,
    }


def observations_page(results: List[dict], total: Optional[int] = None) -> dict:
    return {"total_results": total if total is not None else len(results), "results": results}
