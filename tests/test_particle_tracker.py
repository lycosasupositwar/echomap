"""Targeted unit tests for EchoMap Phase 3 (particle_tracker & engine hook)."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from echomap_engine.engine import compute_map_snapshot, step_tracking
from echomap_engine.particle_tracker import (
    DoorEvent,
    ParticleTracker,
    PlugState,
    RadioLink,
    compute_fingerprint_likelihood,
    wall_collision,
)
from echomap_engine.walkthrough import WalkthroughSession


def _two_room_layout() -> tuple[dict[str, float], list[dict], list[dict]]:
    bounds = {"width_m": 11.5, "height_m": 5.0}
    rooms = [
        {
            "area_id": "salon",
            "name": "Salon",
            "polygon": [[0.0, 0.0], [6.2, 0.0], [6.2, 5.0], [0.0, 5.0], [0.0, 0.0]],
        },
        {
            "area_id": "cuisine",
            "name": "Cuisine",
            "polygon": [[6.2, 0.0], [11.5, 0.0], [11.5, 5.0], [6.2, 5.0], [6.2, 0.0]],
        },
    ]
    walls = [
        {
            "id": "wall_salon_cuisine",
            "from": [6.2, 0.0],
            "to": [6.2, 5.0],
            "attenuation_db": 18.5,
            "type": "load_bearing",
            "area_ids": ["salon", "cuisine"],
        }
    ]
    return bounds, rooms, walls


def test_wall_collision_blocks_closed_wall_and_allows_open_or_grace_door() -> None:
    bounds, rooms, walls = _two_room_layout()

    closed_door = DoorEvent(
        door_id="door_cuisine",
        is_open=False,
        last_opened_ts=None,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )
    assert (
        wall_collision(
            (5.0, 2.5),
            (7.5, 2.5),
            walls,
            door_events=[closed_door],
            timestamp=100.0,
            rooms=rooms,
        )
        is True
    )

    # Batch mode: 1 crossing move + 1 same-room move.
    starts = np.asarray([[5.0, 2.5], [2.0, 2.0]], dtype=np.float64)
    ends = np.asarray([[7.5, 2.5], [4.0, 2.0]], dtype=np.float64)
    batch_hits = wall_collision(
        starts,
        ends,
        walls,
        door_events=[closed_door],
        timestamp=100.0,
        rooms=rooms,
    )
    assert isinstance(batch_hits, np.ndarray)
    assert batch_hits.tolist() == [True, False]

    # Open door allows crossing.
    open_door = DoorEvent(
        door_id="door_cuisine",
        is_open=True,
        last_opened_ts=100.0,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )
    assert (
        wall_collision(
            (5.0, 2.5),
            (7.5, 2.5),
            walls,
            door_events=[open_door],
            timestamp=100.0,
            rooms=rooms,
        )
        is False
    )

    # Closed 15 s ago (< 30 s grace) still allows crossing; 35 s ago blocks again.
    recent_door = DoorEvent(
        door_id="door_cuisine",
        is_open=False,
        last_opened_ts=100.0,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )
    assert (
        wall_collision(
            (5.0, 2.5),
            (7.5, 2.5),
            walls,
            door_events=[recent_door],
            timestamp=115.0,
            rooms=rooms,
        )
        is False
    )
    assert (
        wall_collision(
            (5.0, 2.5),
            (7.5, 2.5),
            walls,
            door_events=[recent_door],
            timestamp=135.0,
            rooms=rooms,
        )
        is True
    )

    # Full ParticleTracker trajectory: blocked while closed, crosses once door opens.
    tracker = ParticleTracker(num_particles=220, seed=42)
    nodes = {
        "n_salon_a": (2.5, 1.0),
        "n_salon_b": (5.5, 4.0),
        "n_cuis_a": (7.2, 1.0),
        "n_cuis_b": (9.2, 4.0),
    }

    for step_idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            csi_links={("n_salon_a", "n_salon_b"): 0.35},
            door_events=[closed_door],
            timestamp=10.0 + step_idx * 0.5,
        )
    assert len(targets) == 1
    assert targets[0]["area_id"] == "salon"
    assert targets[0]["x"] < 6.2

    # Move near doorway inside salon, then activate CSI in cuisine while door is CLOSED.
    for step_idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            radio_links=[
                RadioLink("s_door", (5.2, 1.5), (5.8, 3.5), intensity=2.5, kind="csi"),
            ],
            door_events=[closed_door],
            timestamp=12.0 + step_idx * 0.5,
        )
    for step_idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            radio_links=[
                RadioLink("c_cross", (6.8, 1.5), (8.2, 3.5), intensity=3.2, kind="csi"),
            ],
            door_events=[closed_door],
            timestamp=13.5 + step_idx * 0.5,
        )
    # Closed wall prevents salon target from crossing x=6.2 (and rejects empty-room CSI).
    assert len(targets) == 1
    assert targets[0]["id"] == "person_1"
    assert targets[0]["x"] < 6.2
    assert targets[0]["area_id"] == "salon"

    # Open the door (then rely on 30 s grace window) -> person_1 crosses into cuisine.
    for step_idx in range(6):
        door_state = open_door if step_idx < 2 else DoorEvent(
            door_id="door_cuisine",
            is_open=False,
            last_opened_ts=15.0,
            position=(6.2, 2.5),
            area_ids=("salon", "cuisine"),
        )
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            radio_links=[
                RadioLink("c_cross", (6.8, 1.5), (8.2, 3.5), intensity=3.2, kind="csi"),
            ],
            door_events=[door_state],
            timestamp=15.0 + step_idx * 0.5,
        )
    p1 = next(t for t in targets if t["id"] == "person_1")
    assert p1["x"] > 6.2
    assert p1["area_id"] == "cuisine"
    assert p1["state"] == "moving"


def test_wasp_in_a_box_static_hold_breathing_and_zigbee_plug() -> None:
    bounds, rooms, walls = _two_room_layout()
    closed_door = DoorEvent(
        door_id="door_salon",
        is_open=False,
        last_opened_ts=None,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )
    tracker = ParticleTracker(
        num_particles=200,
        inactivity_timeout_s=10.0,
        plug_power_threshold_w=15.0,
        breathing_threshold=0.03,
        seed=42,
    )

    # Establish occupant inside salon.
    for idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            radio_links=[
                RadioLink("salon_link", (2.0, 1.5), (4.0, 3.5), intensity=2.5, kind="csi")
            ],
            door_events=[closed_door],
            timestamp=10.0 + idx * 0.5,
        )
    assert len(targets) == 1
    assert targets[0]["area_id"] == "salon"

    # 1) No motion links for 25 s (> inactivity_timeout_s=10), but breathing > threshold.
    for ts in (15.0, 25.0, 36.0):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            radio_links=[],
            door_events=[closed_door],
            breathing_by_area={"salon": 0.08},
            timestamp=ts,
        )
    assert len(targets) == 1
    assert targets[0]["id"] == "person_1"
    assert targets[0]["area_id"] == "salon"
    assert targets[0]["state"] == "static"
    assert targets[0]["primary_sensor"] == "csi_breathing:salon"
    assert targets[0]["detected_by"] == ["csi_breathing:salon", "door_salon"]

    # 2) Breathing drops to 0, but Zigbee TV plug consumes 95 W (> 15 W).
    tv_plug = PlugState(
        entity_id="sensor.tv_power",
        area_id="salon",
        power_w=95.0,
        position=(3.2, 2.5),
    )
    for ts in (45.0, 55.0, 65.0):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            radio_links=[],
            door_events=[closed_door],
            power_plugs=[tv_plug],
            breathing_by_area={"salon": 0.0},
            timestamp=ts,
        )
    assert len(targets) == 1
    assert targets[0]["area_id"] == "salon"
    assert targets[0]["state"] == "static"
    assert targets[0]["primary_sensor"] == "sensor.tv_power"
    assert targets[0]["detected_by"] == ["sensor.tv_power", "door_salon"]

    # 3) Plug turns off (1.5 W) and no breathing -> target expires after inactivity_timeout_s.
    idle_plug = {"entity_id": "sensor.tv_power", "area_id": "salon", "power_w": 1.5}
    targets = tracker.step(
        bounds=bounds,
        rooms=rooms,
        inferred_walls=walls,
        radio_links=[],
        door_events=[closed_door],
        power_plugs=[idle_plug],
        breathing_by_area={"salon": 0.0},
        timestamp=78.0,
    )
    assert targets == []


def test_reject_isolated_csi_spike_in_empty_room_without_door_open() -> None:
    bounds, rooms, walls = _two_room_layout()
    closed_door = DoorEvent(
        door_id="door_salon_cuisine",
        is_open=False,
        last_opened_ts=None,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )

    # Case A: completely empty house, single CSI spike in cuisine with closed door.
    empty_tracker = ParticleTracker(num_particles=150, seed=42)
    res_empty = empty_tracker.step(
        bounds=bounds,
        rooms=rooms,
        inferred_walls=walls,
        radio_links=[
            RadioLink("c_spike", (8.0, 1.5), (9.5, 3.5), intensity=2.0, kind="csi")
        ],
        door_events=[closed_door],
        timestamp=10.0,
    )
    assert res_empty == []

    # Case B: person_1 active in salon, cuisine empty & sealed -> sustained CSI spike in cuisine rejected.
    tracker = ParticleTracker(num_particles=180, seed=42)
    for idx in range(2):
        tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            radio_links=[
                RadioLink("s_link", (2.0, 1.5), (4.0, 3.5), intensity=2.5, kind="csi")
            ],
            door_events=[closed_door],
            timestamp=20.0 + idx * 0.5,
        )

    for idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            radio_links=[
                RadioLink("s_link", (2.0, 1.5), (4.0, 3.5), intensity=2.5, kind="csi"),
                RadioLink("c_spike", (8.5, 1.5), (9.5, 3.5), intensity=1.8, kind="csi"),
            ],
            door_events=[closed_door],
            timestamp=21.5 + idx * 0.5,
        )

    assert len(targets) == 1
    assert targets[0]["id"] == "person_1"
    assert targets[0]["area_id"] == "salon"


def test_multi_target_separation_fingerprint_and_inactivity_cleanup() -> None:
    bounds = {"width_m": 10.0, "height_m": 4.0}
    rooms = [
        {
            "area_id": "salon",
            "name": "Salon",
            "polygon": [[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
            "radio_fingerprint": {"csi": {"esp_salon": 0.22, "esp_bureau": 0.03}},
        },
        {
            "area_id": "couloir",
            "name": "Couloir",
            "polygon": [[4.0, 0.0], [6.0, 0.0], [6.0, 4.0], [4.0, 4.0], [4.0, 0.0]],
            "radio_fingerprint": {"csi": {"esp_salon": 0.08, "esp_bureau": 0.08}},
        },
        {
            "area_id": "bureau",
            "name": "Bureau",
            "polygon": [[6.0, 0.0], [10.0, 0.0], [10.0, 4.0], [6.0, 4.0], [6.0, 0.0]],
            "radio_fingerprint": {"csi": {"esp_salon": 0.02, "esp_bureau": 0.24}},
        },
    ]
    walls = [
        {"id": "w1", "from": [4.0, 0.0], "to": [4.0, 4.0], "attenuation_db": 14.0, "type": "load_bearing"},
        {"id": "w2", "from": [6.0, 0.0], "to": [6.0, 4.0], "attenuation_db": 14.0, "type": "load_bearing"},
    ]

    # Verify fingerprint likelihood favors matching room.
    pts = np.asarray([[2.0, 2.0], [8.0, 2.0]], dtype=np.float64)
    fp_weights = compute_fingerprint_likelihood(
        pts,
        rooms,
        {"csi": {"esp_salon": 0.22, "esp_bureau": 0.03}},
    )
    assert fp_weights[0] > fp_weights[1] * 5.0

    tracker = ParticleTracker(num_particles=220, inactivity_timeout_s=8.0, seed=42)
    nodes = {
        "s1": (1.0, 1.0),
        "s2": (3.0, 3.0),
        "b1": (7.0, 1.0),
        "b2": (9.0, 3.0),
    }

    for idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            csi_links={("s1", "s2"): 0.30, ("b1", "b2"): 0.32},
            timestamp=10.0 + idx * 0.5,
        )

    assert len(targets) == 2
    assert {t["id"] for t in targets} == {"person_1", "person_2"}
    assert {t["area_id"] for t in targets} == {"salon", "bureau"}
    dist_between = math.hypot(
        targets[0]["x"] - targets[1]["x"], targets[0]["y"] - targets[1]["y"]
    )
    assert dist_between >= 4.0

    # Stop bureau activity past inactivity_timeout_s while salon remains active.
    for ts in (15.0, 20.0):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            csi_links={("s1", "s2"): 0.30},
            timestamp=ts,
        )
    assert len(targets) == 1
    assert targets[0]["area_id"] == "salon"


def test_engine_step_tracking_json_schema_and_sliding_10s_trail() -> None:
    ftm = {
        ("n1", "n2"): 5.0,
        ("n2", "n3"): 4.0,
        ("n1", "n3"): math.hypot(5.0, 4.0),
    }
    lqi = {("n1", "n2"): 215.0, ("n2", "n3"): 210.0}

    walkthrough = WalkthroughSession()
    walkthrough.record_sample("salon", "Salon", position=(0.0, 0.0), lqi={"n1": 210})
    walkthrough.record_sample("salon", "Salon", position=(5.0, 0.0), lqi={"n1": 205})
    walkthrough.record_sample("salon", "Salon", position=(5.0, 4.0), lqi={"n1": 200})
    walkthrough.record_sample("salon", "Salon", position=(0.0, 4.0), lqi={"n1": 205})

    base_map = compute_map_snapshot(
        ftm_distances=ftm,
        lqi_matrix=lqi,
        walkthrough=walkthrough,
    )
    tracker = ParticleTracker(num_particles=180, trail_window_s=10.0, seed=42)

    snapshot: dict = {}
    for step_idx in range(31):  # t = 100.0 .. 115.0 at 2 Hz
        ts = 100.0 + step_idx * 0.5
        x_mid = 1.0 + 0.1 * step_idx
        snapshot = step_tracking(
            tracker,
            map_snapshot=base_map,
            radio_links=[
                RadioLink(
                    "walk_link",
                    (x_mid, 1.0),
                    (min(5.0, x_mid + 0.4), 3.0),
                    intensity=2.4,
                    kind="csi",
                )
            ],
            timestamp=ts,
        )

    encoded = json.dumps(snapshot)
    decoded = json.loads(encoded)
    assert set(decoded.keys()) == {
        "timestamp",
        "bounds",
        "rooms",
        "inferred_walls",
        "targets",
    }
    assert decoded["timestamp"] == pytest.approx(115.0)
    assert len(decoded["targets"]) == 1

    target = decoded["targets"][0]
    assert set(target.keys()) == {
        "id",
        "x",
        "y",
        "accuracy_m",
        "state",
        "area_id",
        "trail",
        "detected_by",
        "primary_sensor",
    }
    assert target["id"] == "person_1"
    assert target["state"] in {"moving", "static"}
    assert target["area_id"] == "salon"
    assert target["accuracy_m"] >= 0.25
    assert target["detected_by"] == ["walk_link"]
    assert target["primary_sensor"] == "walk_link"

    # Trail covers only the last 10 seconds (21 samples at 0.5 s cadence, not all 31).
    assert 15 <= len(target["trail"]) <= 21
    assert target["trail"][-1] == [target["x"], target["y"]]
    assert target["trail"][0][0] > 1.5


def test_target_detected_by_and_primary_sensor_attribution() -> None:
    from echomap_engine.engine import DemoScenarioSimulator

    bounds, rooms, walls = _two_room_layout()
    nodes = {
        "esp_salon_a": (1.0, 2.5),
        "esp_salon_b": (5.0, 2.5),
        "esp_cuisine_a": (7.0, 2.5),
        "esp_cuisine_b": (10.5, 2.5),
    }
    tracker = ParticleTracker(num_particles=180, inactivity_timeout_s=10.0, seed=42)

    # 1) Active CSI link with node_positions: both endpoints in detected_by, closest is primary_sensor.
    for idx in range(3):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions=nodes,
            radio_links=[
                RadioLink(
                    "csi:esp_salon_a-esp_salon_b",
                    (1.0, 2.5),
                    (5.0, 2.5),
                    intensity=2.6,
                    kind="csi",
                    nodes=("esp_salon_a", "esp_salon_b"),
                ),
                RadioLink(
                    "csi:near_a",
                    (0.8, 2.0),
                    (1.4, 3.0),
                    intensity=3.2,
                    kind="csi",
                    nodes=("esp_salon_a",),
                ),
            ],
            timestamp=10.0 + idx * 0.5,
        )
    assert len(targets) == 1
    assert set(targets[0]["detected_by"]) >= {"esp_salon_a", "esp_salon_b"}
    assert targets[0]["primary_sensor"] == "esp_salon_a"

    # 2) Breathing CSI hold attributes to positioned room node when available.
    closed_door = DoorEvent(
        door_id="door_salon",
        is_open=False,
        position=(6.2, 2.5),
        area_ids=("salon", "cuisine"),
    )
    for ts in (15.0, 25.0):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            inferred_walls=walls,
            node_positions={"esp_salon_a": (1.5, 2.5)},
            radio_links=[],
            door_events=[closed_door],
            breathing_by_area={"salon": 0.09},
            timestamp=ts,
        )
    assert len(targets) == 1
    assert targets[0]["primary_sensor"] == "esp_salon_a"
    assert "esp_salon_a" in targets[0]["detected_by"]
    assert "door_salon" in targets[0]["detected_by"]

    # 3) DemoScenarioSimulator populates non-empty detected_by & primary_sensor on same floor.
    sim = DemoScenarioSimulator(num_targets=2, tick_hz=2.0, seed=42)
    snap = sim.next_snapshot(timestamp=200.0)
    node_floors = {str(n["id"]): n.get("floor_id") for n in snap["nodes"]}
    assert len(snap["targets"]) >= 1
    for target in snap["targets"]:
        assert isinstance(target["detected_by"], list)
        assert len(target["detected_by"]) >= 1
        assert target["primary_sensor"] in target["detected_by"]
        for sid in target["detected_by"]:
            assert node_floors.get(sid) == target["floor_id"]
