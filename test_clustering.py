"""Unit tests for the spatial clustering logic (Option B).

Run: python test_clustering.py
"""
from app.config import AlertRules
from app.clustering import find_clusters, haversine_km
from app.state import ObservationRecord


def rec(oid, taxon, lat, lng, date="2026-10-27"):
    return ObservationRecord(
        observation_id=oid,
        taxon_id=taxon,
        observed_species="Spotted Lanternfly",
        place_guess="",
        latitude=lat,
        longitude=lng,
        observed_on=date,
        created_at=date + "T12:00:00+00:00",
        window_ts=date + "T12:00:00+00:00",
    )


def name_fn(tid):
    return f"taxon {tid}"


RULES = AlertRules(min_occurrences=3, window_days=7, cluster_radius_km=10, cooldown_hours=24)


def test_distance_sanity():
    # Philadelphia -> Harrisburg is ~150 km.
    d = haversine_km(39.9526, -75.1652, 40.2732, -76.8867)
    assert 140 < d < 160, d
    print(f"PASS  distance sanity: Philly->Harrisburg = {d:.0f} km")


def test_three_close_points_form_a_cluster():
    # Three points within ~1-2 km of each other in Harrisburg.
    recs = [
        rec(1, 324726, 40.2732, -76.8867),
        rec(2, 324726, 40.2750, -76.8880),
        rec(3, 324726, 40.2710, -76.8850),
    ]
    clusters = find_clusters(recs, RULES, name_fn)
    assert len(clusters) == 1, clusters
    assert clusters[0].count == 3
    print(f"PASS  3 close points -> 1 cluster of {clusters[0].count}")


def test_scattered_points_no_cluster():
    # Three points in totally different cities (>100 km apart): no cluster.
    recs = [
        rec(1, 324726, 39.9526, -75.1652),  # Philadelphia
        rec(2, 324726, 40.4406, -79.9959),  # Pittsburgh
        rec(3, 324726, 41.2412, -77.0011),  # Williamsport
    ]
    clusters = find_clusters(recs, RULES, name_fn)
    assert len(clusters) == 0, clusters
    print("PASS  scattered points -> no cluster")


def test_below_threshold_no_cluster():
    # Only 2 close points, threshold is 3: no cluster.
    recs = [
        rec(1, 324726, 40.2732, -76.8867),
        rec(2, 324726, 40.2750, -76.8880),
    ]
    clusters = find_clusters(recs, RULES, name_fn)
    assert len(clusters) == 0, clusters
    print("PASS  2 close points (threshold 3) -> no cluster")


def test_different_species_not_merged():
    # 2 lanternfly + 1 ash borer at same spot: neither species hits 3.
    recs = [
        rec(1, 324726, 40.2732, -76.8867),
        rec(2, 324726, 40.2740, -76.8870),
        rec(3, 53547, 40.2735, -76.8868),
    ]
    clusters = find_clusters(recs, RULES, name_fn)
    assert len(clusters) == 0, clusters
    print("PASS  mixed species below per-species threshold -> no cluster")


def test_two_separate_clusters():
    # One cluster in Harrisburg, one in Philly, each with 3 points.
    recs = [
        rec(1, 324726, 40.2732, -76.8867),
        rec(2, 324726, 40.2750, -76.8880),
        rec(3, 324726, 40.2710, -76.8850),
        rec(4, 324726, 39.9526, -75.1652),
        rec(5, 324726, 39.9540, -75.1660),
        rec(6, 324726, 39.9510, -75.1640),
    ]
    clusters = find_clusters(recs, RULES, name_fn)
    assert len(clusters) == 2, clusters
    assert all(c.count == 3 for c in clusters), clusters
    print("PASS  two separate hotspots -> 2 clusters")


if __name__ == "__main__":
    test_distance_sanity()
    test_three_close_points_form_a_cluster()
    test_scattered_points_no_cluster()
    test_below_threshold_no_cluster()
    test_different_species_not_merged()
    test_two_separate_clusters()
    print("\nALL CLUSTERING TESTS PASSED")
