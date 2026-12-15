"""Targeted unit tests for EchoMap Phase 2 Lot 2 (walkthrough calibration)."""

from __future__ import annotations

import math

import pytest

from echomap_engine.engine import compute_map_snapshot
from echomap_engine.walkthrough import WalkthroughSession


def test_walkthrough_convex_hull_and_fingerprint_centroid() -> None:
    session = WalkthroughSession()
    # Square corners + 1 interior point that must be excluded from the convex hull.
    session.record_sample(
        "salon",
        "Salon",
        position=(0.0, 0.0),
        csi={"esp_salon": 0.12, "esp_couloir": 0.04},
        lqi={"router_1": 210, "router_2": 140},
        timestamp=1000.0,
    )
    session.record_sample(
        "salon",
        "Salon",
        position=(4.0, 0.0),
        csi={"esp_salon": 0.16, "esp_couloir": 0.06},
        lqi={"router_1": 190},
        timestamp=1001.0,
    )
    session.record_sample(
        "salon",
        "Salon",
        position=(2.0, 1.5),  # interior point
        csi={"esp_salon": 0.20},
        lqi={"router_1": 200, "router_2": 160},
        timestamp=1002.0,
    )
    session.record_sample(
        "salon",
        "Salon",
        position=(4.0, 3.0),
        csi={"esp_salon": 0.14},
        lqi={"router_2": 150},
        timestamp=1003.0,
    )
    session.record_sample(
        "salon",
        "Salon",
        position=(0.0, 3.0),
        csi={"esp_salon": 0.18, "esp_couloir": 0.05},
        lqi={"router_1": 200},
        timestamp=1004.0,
    )

    rooms = session.to_room_dicts()
    assert len(rooms) == 1
    room = rooms[0]
    assert room["area_id"] == "salon"
    assert room["name"] == "Salon"

    polygon = room["polygon"]
    assert polygon[0] == polygon[-1]
    assert len(polygon) == 5  # 4 hull vertices + closing vertex
    assert [2.0, 1.5] not in polygon

    fp = room["radio_fingerprint"]
    assert fp["sample_count"] == 5
    assert fp["csi"]["esp_salon"] == pytest.approx(0.16, abs=1e-4)
    assert fp["csi"]["esp_couloir"] == pytest.approx(0.05, abs=1e-4)
    assert fp["lqi"]["router_1"] == pytest.approx(200.0, abs=1e-2)
    assert fp["lqi"]["router_2"] == pytest.approx(150.0, abs=1e-2)


def test_walkthrough_step_heading_odometry_and_degenerate_bboxes() -> None:
    session = WalkthroughSession(initial_position=(0.0, 0.0), default_padding_m=0.5)
    s1 = session.record_sample(
        "couloir",
        "Couloir",
        step_distance_m=2.0,
        heading_deg=0.0,
        csi={"esp_1": 0.09},
    )
    s2 = session.record_sample(
        "couloir",
        "Couloir",
        step_distance_m=3.0,
        heading_deg=90.0,
        csi={"esp_1": 0.11},
    )
    assert s1.position[0] == pytest.approx(2.0, abs=1e-6)
    assert s1.position[1] == pytest.approx(0.0, abs=1e-6)
    assert s2.position[0] == pytest.approx(2.0, abs=1e-6)
    assert s2.position[1] == pytest.approx(3.0, abs=1e-6)

    # Single-point room also produces a closed padded rectangle.
    session.record_sample(
        "bureau",
        "Bureau",
        position=(5.0, 5.0),
        lqi={"router_b": 220},
    )

    rooms = {r["area_id"]: r for r in session.to_room_dicts()}
    assert set(rooms.keys()) == {"bureau", "couloir"}

    for room in rooms.values():
        poly = room["polygon"]
        assert poly[0] == poly[-1]
        assert len(poly) == 5

    # Bureau padded +/- 0.5 around (5.0, 5.0)
    assert rooms["bureau"]["polygon"] == [
        [4.5, 4.5],
        [5.5, 4.5],
        [5.5, 5.5],
        [4.5, 5.5],
        [4.5, 4.5],
    ]


def test_compute_map_snapshot_optional_rooms_hook() -> None:
    ftm = {
        ("a", "b"): 3.0,
        ("b", "c"): 4.0,
        ("a", "c"): math.hypot(3.0, 4.0),
    }
    without_rooms = compute_map_snapshot(ftm_distances=ftm)
    assert "rooms" not in without_rooms

    session = WalkthroughSession()
    session.record_sample("cuisine", "Cuisine", position=(0.0, 0.0), lqi={"r1": 215})
    session.record_sample("cuisine", "Cuisine", position=(2.5, 0.0), lqi={"r1": 205})
    session.record_sample("cuisine", "Cuisine", position=(2.5, 2.0), lqi={"r1": 195})

    with_rooms = compute_map_snapshot(ftm_distances=ftm, walkthrough=session)
    assert "rooms" in with_rooms
    assert len(with_rooms["rooms"]) == 1
    assert with_rooms["rooms"][0]["area_id"] == "cuisine"
    assert set(with_rooms["rooms"][0].keys()) == {
        "area_id",
        "name",
        "polygon",
        "radio_fingerprint",
    }
