"""Targeted unit tests for EchoMap Phase 2 Lot 1 (map_solver)."""

from __future__ import annotations

import json
import math

import pytest

from echomap_engine.engine import compute_map_snapshot
from echomap_engine.map_solver import (
    RadioPropagationModel,
    build_spatial_map,
    infer_walls,
    solve_node_positions,
)


def _euclid(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def test_solve_node_positions_rectangle_ftm_accuracy() -> None:
    # True positions: A(0,0), B(4,0), C(4,3), D(0,3)
    ftm = {
        ("a", "b"): 4.0,
        ("b", "c"): 3.0,
        ("c", "d"): 4.0,
        ("a", "d"): 3.0,
        ("a", "c"): 5.0,
        ("b", "d"): 5.0,
    }
    pos = solve_node_positions(ftm_distances=ftm)
    assert set(pos.keys()) == {"a", "b", "c", "d"}

    # All coordinates shifted to non-negative quadrant.
    for x, y in pos.values():
        assert x >= 0.0
        assert y >= 0.0

    # Pairwise Euclidean distances must match input FTM distances up to isometry.
    for (u, v), expected in ftm.items():
        assert _euclid(pos[u], pos[v]) == pytest.approx(expected, abs=1e-2)


def test_partial_graph_ftm_override_and_disconnected_node() -> None:
    model = RadioPropagationModel()
    # Collinear chain A - B - C with missing A-C link completed via shortest path (3 + 4 = 7 m).
    # Provide noisy LQI on A-B that should be overridden by FTM = 3.0 m.
    ftm = {
        ("a", "b"): 3.0,
        ("b", "c"): 4.0,
    }
    lqi = {
        ("a", "b"): 20.0,  # would imply very long pseudo-distance if not overridden
    }
    pos = solve_node_positions(
        ftm_distances=ftm,
        lqi_matrix=lqi,
        model=model,
    )
    assert set(pos.keys()) == {"a", "b", "c"}
    assert _euclid(pos["a"], pos["b"]) == pytest.approx(3.0, abs=0.05)
    assert _euclid(pos["b"], pos["c"]) == pytest.approx(4.0, abs=0.05)
    assert _euclid(pos["a"], pos["c"]) == pytest.approx(7.0, abs=0.05)

    # Disconnected node must still produce finite, non-negative coordinates.
    pos_with_isolated = solve_node_positions(
        ftm_distances=ftm,
        lqi_matrix=lqi,
        node_ids=["a", "b", "c", "isolated"],
        model=model,
    )
    assert set(pos_with_isolated.keys()) == {"a", "b", "c", "isolated"}
    for x, y in pos_with_isolated.values():
        assert math.isfinite(x) and math.isfinite(y)
        assert x >= 0.0 and y >= 0.0


def test_solve_node_positions_small_node_counts() -> None:
    assert solve_node_positions() == {}
    assert solve_node_positions(node_ids=["only"]) == {"only": (0.0, 0.0)}

    two_linked = solve_node_positions(ftm_distances={("n1", "n2"): 3.5})
    assert _euclid(two_linked["n1"], two_linked["n2"]) == pytest.approx(3.5)

    two_unlinked = solve_node_positions(node_ids=["n1", "n2"])
    assert _euclid(two_unlinked["n1"], two_unlinked["n2"]) == pytest.approx(2.0)


def test_infer_walls_classification_and_perpendicular_geometry() -> None:
    model = RadioPropagationModel()
    # Two horizontal pairs at distance 2.0 m (expected PL ~ 47.2 dB) and one clear LoS pair.
    positions = {
        "a": (0.0, 0.0),
        "b": (2.0, 0.0),
        "c": (0.0, 4.0),
        "d": (2.0, 4.0),
        "e": (0.0, 8.0),
        "f": (2.0, 8.0),
    }
    # Expected PL at 2.0 m is ~47.22 dB.
    # lqi=20 -> PL ~ 90.3 dB (excess ~ 43.1 dB -> load_bearing)
    # lqi=165 -> PL ~ 56.2 dB (excess ~ 9.0 dB -> partition)
    # lqi=230 -> PL ~ 40.9 dB (no excess -> no wall)
    lqi = {
        ("a", "b"): 20.0,
        ("c", "d"): 165.0,
        ("e", "f"): 230.0,
    }
    walls = infer_walls(
        positions,
        lqi_matrix=lqi,
        model=model,
        max_pair_distance_m=6.0,
        partition_threshold_db=6.0,
        load_bearing_threshold_db=12.0,
        wall_segment_length_m=1.6,
    )
    by_pair = {w.node_pair: w for w in walls}
    assert set(by_pair.keys()) == {("a", "b"), ("c", "d")}
    assert by_pair[("a", "b")].wall_type == "load_bearing"
    assert by_pair[("c", "d")].wall_type == "partition"

    # Check perpendicular bisector geometry for ("a", "b") at midpoint (1.0, 0.0).
    w_ab = by_pair[("a", "b")]
    mid_x = (w_ab.start[0] + w_ab.end[0]) / 2.0
    mid_y = (w_ab.start[1] + w_ab.end[1]) / 2.0
    assert mid_x == pytest.approx(1.0)
    assert mid_y == pytest.approx(0.0)
    # Segment runs vertically along y from -0.8 to +0.8 (dot product with (2, 0) is 0).
    vx = w_ab.end[0] - w_ab.start[0]
    vy = w_ab.end[1] - w_ab.start[1]
    assert vx * 2.0 + vy * 0.0 == pytest.approx(0.0)
    assert math.hypot(vx, vy) == pytest.approx(1.6)


def test_build_spatial_map_schema_and_engine_hook() -> None:
    ftm = {
        ("esp1", "esp2"): 2.5,
        ("esp2", "esp3"): 3.0,
        ("esp1", "esp3"): math.hypot(2.5, 3.0),
    }
    lqi = {
        ("esp1", "esp2"): 40.0,
        ("esp2", "esp3"): 220.0,
    }

    result = build_spatial_map(ftm_distances=ftm, lqi_matrix=lqi)
    payload = result.to_dict()
    assert set(payload.keys()) == {"bounds", "nodes", "inferred_walls"}
    assert payload["bounds"]["width_m"] > 0.0
    assert payload["bounds"]["height_m"] > 0.0
    assert len(payload["nodes"]) == 3
    for node in payload["nodes"]:
        assert set(node.keys()) == {"id", "x", "y"}

    assert len(payload["inferred_walls"]) == 1
    wall = payload["inferred_walls"][0]
    assert set(wall.keys()) == {"from", "to", "attenuation_db", "type"}
    assert wall["type"] == "load_bearing"
    assert json.loads(result.to_json()) == payload

    # Engine hook returns identical structure.
    assert compute_map_snapshot(ftm_distances=ftm, lqi_matrix=lqi) == payload
