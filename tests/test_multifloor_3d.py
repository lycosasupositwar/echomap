"""Unit tests for EchoMap Multi-floor / 3D support (Lot 1)."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import types
from typing import Any
from urllib import error as urllib_error, request as urllib_request

import pytest

from custom_components.echomap import discovery
from custom_components.echomap.const import DATA_HUB, DOMAIN
from custom_components.echomap.discovery import (
    async_discover_ha_context,
    merge_discovery_with_options,
)
from custom_components.echomap.hub import EchoMapHub
from custom_components.echomap.websocket_api import ws_save_layout
from custom_components.echomap.zigbee_topology import (
    ZigbeeTopologyCollector,
    collect_z2m_linkquality_fallback,
    parse_z2m_networkmap,
    resolve_lqi_matrix_by_device_name,
)
from echomap_engine.engine import (
    DemoScenarioSimulator,
    LiveIngestionPipeline,
    compute_map_snapshot,
)
from echomap_engine.map_solver import (
    RadioPropagationModel,
    compute_plan_bounds,
    generate_initial_room_layouts,
    place_nodes_with_rooms_and_overrides,
    polygon_bbox,
    project_horizontal_distance,
    solve_node_positions,
)
from echomap_engine.particle_tracker import DoorEvent, ParticleTracker, RadioLink
from echomap_engine.server import EchoMapEngineServer


class _FakeFloorRegistry:
    def __init__(self, floors: list[tuple[str, str, int, float | None]]) -> None:
        self.floors = {
            fid: types.SimpleNamespace(
                floor_id=fid,
                name=name,
                level=level,
                elevation_m=elev,
            )
            for fid, name, level, elev in floors
        }

    def async_list_floors(self) -> list[Any]:
        return list(self.floors.values())


class _FakeAreaRegistry:
    def __init__(self, areas: list[tuple[str, str, str | None]]) -> None:
        self._areas = {
            aid: types.SimpleNamespace(id=aid, name=name, floor_id=floor_id)
            for aid, name, floor_id in areas
        }

    def async_list_areas(self) -> list[Any]:
        return list(self._areas.values())


class _FakeDeviceRegistry:
    def __init__(self, devices: dict[str, tuple[str | None, str | None]]) -> None:
        self.devices = {
            did: types.SimpleNamespace(id=did, area_id=area_id, floor_id=floor_id)
            for did, (area_id, floor_id) in devices.items()
        }

    def async_get(self, device_id: str) -> Any:
        return self.devices.get(device_id)


class _FakeEntityRegistry:
    def __init__(self, entries: list[Any]) -> None:
        self.entities = {entry.entity_id: entry for entry in entries}


class _FakeState:
    def __init__(
        self,
        entity_id: str,
        state: str,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = dict(attributes or {})


class _FakeStatesManager:
    def __init__(self, states: list[_FakeState] | None = None) -> None:
        self._states = {s.entity_id: s for s in (states or [])}

    def get(self, entity_id: str) -> _FakeState | None:
        return self._states.get(entity_id)

    def async_all(self, domain_filter: str | None = None) -> list[_FakeState]:
        return list(self._states.values())


class _FakeConnection:
    def __init__(self, *, is_admin: bool = True) -> None:
        self.user = types.SimpleNamespace(is_admin=is_admin)
        self.subscriptions: dict[int, Any] = {}
        self.messages: list[tuple[str, Any]] = []

    def send_result(self, msg_id: int, payload: Any = None) -> None:
        self.messages.append(("result", {"id": msg_id, "result": payload}))

    def send_error(self, msg_id: int, code: str, message: str) -> None:
        self.messages.append(
            ("error", {"id": msg_id, "error": {"code": code, "message": message}})
        )


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib_request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=2.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib_error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


def _lqi_for_3d_link(
    model: RadioPropagationModel,
    p_a: tuple[float, float],
    level_a: int,
    p_b: tuple[float, float],
    level_b: int,
) -> float:
    d_xy = math.hypot(p_a[0] - p_b[0], p_a[1] - p_b[1])
    dz = (level_a - level_b) * 2.7
    d_3d = math.hypot(d_xy, dz)
    pl_db = model.expected_path_loss_db(d_3d) + abs(level_a - level_b) * model.slab_attenuation_db
    lqi = 255.0 * (model.pl_max_db - pl_db) / (model.pl_max_db - model.pl_min_db)
    return max(1.0, min(255.0, lqi))


def test_floor_registry_discovery_and_ingest_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        floor_reg = _FakeFloorRegistry(
            [
                ("etage_1", "1er étage", 1, None),
                ("cave", "Cave", -1, None),
                ("rdc", "RDC", 0, None),
            ]
        )
        area_reg = _FakeAreaRegistry(
            [
                ("atelier_cave", "Atelier Cave", "cave"),
                ("salon", "Salon", "rdc"),
                ("chambre", "Chambre", "etage_1"),
                ("annexe", "Annexe", None),
            ]
        )
        device_reg = _FakeDeviceRegistry(
            {
                "dev_plug_cave": ("atelier_cave", None),
                "dev_plug_rdc": ("salon", "rdc"),
                "dev_plug_orphan": (None, None),
            }
        )
        entity_entries = [
            types.SimpleNamespace(
                entity_id="sensor.prise_cave_power",
                platform="zha",
                area_id=None,
                device_id="dev_plug_cave",
                device_class="power",
                original_device_class=None,
                unique_id="plug_cave",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_rdc_power",
                platform="zha",
                area_id=None,
                device_id="dev_plug_rdc",
                device_class="power",
                original_device_class=None,
                unique_id="plug_rdc",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_sans_etage_power",
                platform="zha",
                area_id=None,
                device_id="dev_plug_orphan",
                device_class="power",
                original_device_class=None,
                unique_id="plug_orphan",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.esp_etage_csi_variance",
                platform="esphome",
                area_id="chambre",
                device_id=None,
                device_class=None,
                original_device_class=None,
                unique_id="csi_etage",
                disabled_by=None,
            ),
        ]
        entity_reg = _FakeEntityRegistry(entity_entries)

        monkeypatch.setattr(discovery, "fr", types.SimpleNamespace(async_get=lambda _h: floor_reg))
        monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
        monkeypatch.setattr(discovery, "dr", types.SimpleNamespace(async_get=lambda _h: device_reg))
        monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))

        states = _FakeStatesManager(
            [
                _FakeState("sensor.prise_cave_power", "25.0"),
                _FakeState("sensor.prise_rdc_power", "40.0"),
                _FakeState("sensor.prise_sans_etage_power", "12.0"),
                _FakeState("sensor.esp_etage_csi_variance", "0.35"),
            ]
        )
        hass = types.SimpleNamespace(
            data={},
            states=states,
            config=types.SimpleNamespace(path=lambda *parts: str(tmp_path / parts[-1])),
        )

        discovered = await async_discover_ha_context(hass)
        assert discovered["floors"] == [
            {"floor_id": "cave", "name": "Cave", "level": -1, "elevation_m": -2.7},
            {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
            {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
        ]
        rooms_by_id = {r["area_id"]: r for r in discovered["rooms"]}
        assert rooms_by_id["atelier_cave"]["floor_id"] == "cave"
        assert rooms_by_id["salon"]["floor_id"] == "rdc"
        assert rooms_by_id["chambre"]["floor_id"] == "etage_1"
        assert rooms_by_id["annexe"]["floor_id"] is None

        nodes_by_id = {n["id"]: n for n in discovered["nodes"]}
        assert nodes_by_id["prise_cave"]["floor_id"] == "cave"
        assert nodes_by_id["prise_rdc"]["floor_id"] == "rdc"
        assert nodes_by_id["sensor.esp_etage_csi_variance"]["floor_id"] == "etage_1"
        assert nodes_by_id["prise_sans_etage"]["floor_id"] is None

        merged = merge_discovery_with_options(discovered, auto_discover=True)
        assert merged["floors"] == discovered["floors"]
        assert {n["id"]: n["floor_id"] for n in merged["nodes"]} == {
            n["id"]: n["floor_id"] for n in discovered["nodes"]
        }

        pushed: list[dict[str, Any]] = []
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "engine_layout.json",
            on_ingest=lambda payload: pushed.append(dict(payload)) or {"status": "ingested"},
        )
        await server.start()
        try:
            hub = EchoMapHub(
                hass,
                engine_url=f"http://127.0.0.1:{server.bound_port}",
                layout_storage_path=tmp_path / "ha_layout.json",
            )
            await hub.async_refresh_discovery(auto_discover=True, push_to_engine=True)
            assert len(pushed) == 1
            assert pushed[0]["floors"] == discovered["floors"]
            pushed_nodes = {n["id"]: n for n in pushed[0]["nodes"]}
            assert pushed_nodes["prise_cave"]["floor_id"] == "cave"
            assert pushed_nodes["prise_sans_etage"]["floor_id"] is None
            await hub.async_stop()
        finally:
            await server.stop()

        # Fallback when floor_registry is absent.
        monkeypatch.setattr(discovery, "fr", None)
        fallback_disc = await async_discover_ha_context(hass)
        assert fallback_disc["floors"] == []

    asyncio.run(_run())


def test_layout_overrides_persistence_priority_and_unassigned_nodes(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        engine_layout_path = tmp_path / "layout_overrides.json"
        ha_layout_path = tmp_path / "ha_layout.json"

        pipeline = LiveIngestionPipeline(particle_count=120, seed=7)
        server_box: dict[str, EchoMapEngineServer] = {}

        def _on_ingest(payload: dict[str, Any]) -> dict[str, Any]:
            snap = pipeline.ingest(payload)
            server_box["srv"].update_snapshot(snap)
            return {"status": "ingested"}

        def _on_layout_saved(saved: dict[str, Any]) -> None:
            snap = pipeline.set_layout_overrides(saved)
            if pipeline.has_data:
                server_box["srv"].update_snapshot(snap)

        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=engine_layout_path,
            on_layout_saved=_on_layout_saved,
            on_ingest=_on_ingest,
        )
        server_box["srv"] = server
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"

        try:
            ingest_payload = {
                "floors": [
                    {"floor_id": "cave", "name": "Cave", "level": -1, "elevation_m": -2.7},
                    {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
                    {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
                ],
                "rooms": [
                    {
                        "area_id": "salon",
                        "name": "Salon",
                        "floor_id": "rdc",
                        "polygon": [[0.0, 0.0], [5.0, 0.0], [5.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
                    },
                    {
                        "area_id": "chambre",
                        "name": "Chambre",
                        "floor_id": "etage_1",
                        "polygon": [[0.0, 0.0], [5.0, 0.0], [5.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
                    },
                ],
                "nodes": [
                    {"id": "prise_rdc", "area_id": "salon", "floor_id": "rdc"},
                    {"id": "prise_wrong_ha", "area_id": "salon", "floor_id": "rdc"},
                    {"id": "prise_unassigned", "area_id": None, "floor_id": None},
                ],
                "ftm_distances": {
                    "prise_rdc|prise_wrong_ha": 4.2,
                    "prise_rdc|prise_unassigned": 3.0,
                    "prise_wrong_ha|prise_unassigned": 3.6,
                },
                "csi_samples": {"prise_rdc|prise_unassigned": 0.5},
                "timestamp": 100.0,
            }
            st_ing, _ = await asyncio.to_thread(
                _http_json, f"{base_url}/ingest", method="POST", payload=ingest_payload
            )
            assert st_ing == 200

            st_s0, snap0 = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert st_s0 == 200
            assert snap0["unassigned_nodes"] == ["prise_unassigned"]
            n0 = {n["id"]: n for n in snap0["nodes"]}
            assert n0["prise_wrong_ha"]["floor_id"] == "rdc"
            assert n0["prise_wrong_ha"]["z"] == pytest.approx(0.0)

            # Save overrides via HA WebSocket echomap/save_layout (admin).
            hass = types.SimpleNamespace(
                data={},
                config=types.SimpleNamespace(path=lambda *parts: ""),
            )
            hub = EchoMapHub(
                hass,
                engine_url=base_url,
                layout_storage_path=ha_layout_path,
            )
            hass.data[DOMAIN] = {DATA_HUB: hub}
            admin_conn = _FakeConnection(is_admin=True)
            stairs = [
                {
                    "id": "stair_main",
                    "x": 2.5,
                    "y": 3.5,
                    "from_floor": "rdc",
                    "to_floor": "etage_1",
                    "radius_m": 1.2,
                }
            ]
            overrides = {
                "prise_wrong_ha": "etage_1",
                "prise_unassigned": "cave",
            }
            await ws_save_layout(
                hass,
                admin_conn,
                {
                    "id": 1,
                    "type": "echomap/save_layout",
                    "node_floor_overrides": overrides,
                    "stairs": stairs,
                },
            )
            res = admin_conn.messages[0][1]["result"]
            assert res["saved"] is True
            assert res["synced_to_engine"] is True
            assert engine_layout_path.exists()

            persisted = json.loads(engine_layout_path.read_text(encoding="utf-8"))
            assert persisted["node_floor_overrides"] == overrides
            assert persisted["stairs"] == stairs

            # Immediate update on GET /snapshot without another /ingest.
            st_s1, snap1 = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert st_s1 == 200
            assert snap1["unassigned_nodes"] == []
            assert snap1["node_floor_overrides"] == overrides
            assert snap1["stairs"] == stairs
            n1 = {n["id"]: n for n in snap1["nodes"]}
            assert n1["prise_rdc"]["floor_id"] == "rdc"
            assert n1["prise_rdc"]["z"] == pytest.approx(0.0)
            assert n1["prise_wrong_ha"]["floor_id"] == "etage_1"
            assert n1["prise_wrong_ha"]["z"] == pytest.approx(2.7)
            assert n1["prise_unassigned"]["floor_id"] == "cave"
            assert n1["prise_unassigned"]["z"] == pytest.approx(-2.7)

            # Direct POST /layout also persists and updates immediately.
            st_post, post_resp = await asyncio.to_thread(
                _http_json,
                f"{base_url}/layout",
                method="POST",
                payload={"node_floor_overrides": {"prise_wrong_ha": "cave"}},
            )
            assert st_post == 200
            assert post_resp["layout"]["node_floor_overrides"] == {
                "prise_wrong_ha": "cave"
            }
            st_s2, snap2 = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert st_s2 == 200
            assert snap2["unassigned_nodes"] == ["prise_unassigned"]
            n2 = {n["id"]: n for n in snap2["nodes"]}
            assert n2["prise_wrong_ha"]["floor_id"] == "cave"
            assert n2["prise_wrong_ha"]["z"] == pytest.approx(-2.7)
            await hub.async_stop()
        finally:
            await server.stop()

        # Restart simulation: a new server instance reloads layout_overrides.json automatically.
        restarted_server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=engine_layout_path,
        )
        assert restarted_server.layout_overrides["node_floor_overrides"] == {
            "prise_wrong_ha": "cave"
        }
        assert len(restarted_server.layout_overrides["stairs"]) == 1

    asyncio.run(_run())


def test_3d_interfloor_mds_alignment_with_slab_attenuation_and_demo_3_floors() -> None:
    model = RadioPropagationModel(slab_attenuation_db=18.0)
    assert project_horizontal_distance(math.hypot(3.0, 2.7), 2.7) == pytest.approx(3.0)
    assert project_horizontal_distance(2.0, 2.7) == pytest.approx(0.0)

    floors = [
        {"floor_id": "cave", "name": "Cave", "level": -1, "elevation_m": -2.7},
        {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
        {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
    ]

    # Stacked 4x3 rectangle corners across 3 levels.
    true_xy = {
        "c1": (0.0, 0.0),
        "c2": (4.0, 0.0),
        "c3": (4.0, 3.0),
        "r1": (0.0, 0.0),
        "r2": (4.0, 0.0),
        "r3": (4.0, 3.0),
        "r4": (0.0, 3.0),
        "e1": (0.0, 0.0),
        "e2": (4.0, 0.0),
        "e3": (0.0, 3.0),
        "orphan": (2.0, 1.5),
    }
    true_level = {
        "c1": -1,
        "c2": -1,
        "c3": -1,
        "r1": 0,
        "r2": 0,
        "r3": 0,
        "r4": 0,
        "e1": 1,
        "e2": 1,
        "e3": 1,
        "orphan": 0,
    }
    ha_node_floors = {
        "c1": "cave",
        "c2": "cave",
        "c3": "cave",
        "r1": "rdc",
        "r2": "rdc",
        "r3": "rdc",
        "r4": "etage_1",  # Wrong HA floor; overridden below back to rdc.
        "e1": "etage_1",
        "e2": "etage_1",
        "e3": "etage_1",
        "orphan": None,
    }
    node_floor_overrides = {"r4": "rdc"}

    resolved_true_floors = {
        "c1": "cave",
        "c2": "cave",
        "c3": "cave",
        "r1": "rdc",
        "r2": "rdc",
        "r3": "rdc",
        "r4": "rdc",
        "e1": "etage_1",
        "e2": "etage_1",
        "e3": "etage_1",
    }

    # Build LQI matrix for intra-floor links and adjacent-floor links (with 18 dB slab loss).
    lqi_matrix: dict[tuple[str, str], float] = {}
    ftm_distances: dict[tuple[str, str], float] = {}
    all_assigned = sorted(resolved_true_floors.keys())
    for idx, a in enumerate(all_assigned):
        for b in all_assigned[idx + 1 :]:
            lvl_diff = abs(true_level[a] - true_level[b])
            if lvl_diff <= 1:
                lqi_matrix[(a, b)] = _lqi_for_3d_link(
                    model, true_xy[a], true_level[a], true_xy[b], true_level[b]
                )
                d_3d = math.hypot(
                    math.hypot(true_xy[a][0] - true_xy[b][0], true_xy[a][1] - true_xy[b][1]),
                    (true_level[a] - true_level[b]) * 2.7,
                )
                if d_3d > 0.1:
                    ftm_distances[(a, b)] = d_3d

    # Connect orphan with same-floor FTM distances so its XY position is well-defined.
    for r_id in ("r1", "r2", "r3", "r4"):
        ftm_distances[("orphan", r_id)] = math.hypot(
            true_xy["orphan"][0] - true_xy[r_id][0],
            true_xy["orphan"][1] - true_xy[r_id][1],
        )

    snap = compute_map_snapshot(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        model=model,
        floors=floors,
        node_floors=ha_node_floors,
        node_floor_overrides=node_floor_overrides,
        stairs=[
            {"id": "st_1", "x": 2.0, "y": 2.5, "from_floor": "rdc", "to_floor": "etage_1", "radius_m": 1.2}
        ],
    )
    assert snap["unassigned_nodes"] == ["orphan"]
    assert snap["node_floor_overrides"] == {"r4": "rdc"}
    nodes_by_id = {n["id"]: n for n in snap["nodes"]}
    assert nodes_by_id["c1"]["floor_id"] == "cave"
    assert nodes_by_id["c1"]["z"] == pytest.approx(-2.7)
    assert nodes_by_id["r4"]["floor_id"] == "rdc"
    assert nodes_by_id["r4"]["z"] == pytest.approx(0.0)
    assert nodes_by_id["e1"]["floor_id"] == "etage_1"
    assert nodes_by_id["e1"]["z"] == pytest.approx(2.7)
    assert nodes_by_id["orphan"]["floor_id"] is None

    # Vertically stacked nodes (c1, r1, e1) and (c2, r2, e2) align horizontally in XY.
    for stack in (("c1", "r1", "e1"), ("c2", "r2", "e2")):
        ref_x, ref_y = nodes_by_id[stack[0]]["x"], nodes_by_id[stack[0]]["y"]
        for nid in stack[1:]:
            assert math.hypot(nodes_by_id[nid]["x"] - ref_x, nodes_by_id[nid]["y"] - ref_y) < 0.25

    # Inter-floor links must NOT produce spurious inferred walls.
    assert snap["inferred_walls"] == []

    # Verify pure LQI 3D solver also aligns floors using slab_attenuation_db.
    lqi_positions = solve_node_positions(
        lqi_matrix=lqi_matrix,
        model=model,
        floors=floors,
        node_floors=ha_node_floors,
        node_floor_overrides=node_floor_overrides,
    )
    assert math.hypot(
        lqi_positions["c1"][0] - lqi_positions["r1"][0],
        lqi_positions["c1"][1] - lqi_positions["r1"][1],
    ) < 0.75
    assert math.hypot(
        lqi_positions["e1"][0] - lqi_positions["r1"][0],
        lqi_positions["e1"][1] - lqi_positions["r1"][1],
    ) < 0.75

    # Verify DemoScenarioSimulator exercises 3 floors, unassigned plug, and multi-level target.
    sim = DemoScenarioSimulator(num_targets=2, tick_hz=2.0, seed=42)
    seen_floors: set[str] = set()
    for idx in range(22):
        demo_snap = sim.next_snapshot(timestamp=1000.0 + idx * 0.5)
        assert [f["floor_id"] for f in demo_snap["floors"]] == ["cave", "rdc", "etage_1"]
        assert "prise_sans_etage" in demo_snap["unassigned_nodes"]
        p1 = next(t for t in demo_snap["targets"] if t["id"] == "person_1")
        if p1["floor_id"]:
            seen_floors.add(p1["floor_id"])
    assert seen_floors == {"cave", "rdc", "etage_1"}


def test_particle_tracker_stair_and_door_controlled_floor_transitions() -> None:
    bounds = {"width_m": 10.0, "height_m": 6.0}
    floors = [
        {"floor_id": "cave", "name": "Cave", "level": -1, "elevation_m": -2.7},
        {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
        {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
    ]
    rooms = [
        {
            "area_id": "atelier_cave",
            "name": "Atelier",
            "floor_id": "cave",
            "z": -2.7,
            "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 6.0], [0.0, 6.0], [0.0, 0.0]],
        },
        {
            "area_id": "salon",
            "name": "Salon",
            "floor_id": "rdc",
            "z": 0.0,
            "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 6.0], [0.0, 6.0], [0.0, 0.0]],
        },
        {
            "area_id": "chambre",
            "name": "Chambre",
            "floor_id": "etage_1",
            "z": 2.7,
            "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 6.0], [0.0, 6.0], [0.0, 0.0]],
        },
    ]
    stairs = [
        {
            "id": "stair_rdc_etage1",
            "x": 8.0,
            "y": 4.5,
            "from_floor": "rdc",
            "to_floor": "etage_1",
            "radius_m": 1.2,
        }
    ]

    tracker = ParticleTracker(
        num_particles=200,
        csi_only_spawn_confirm_steps=1,
        seed=42,
    )

    # 1. Start occupant on RDC at (2.0, 2.0), far from stair at (8.0, 4.5).
    for idx in range(2):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            floors=floors,
            stairs=stairs,
            radio_links=[
                RadioLink("rdc_init", (1.6, 1.5), (2.4, 2.5), intensity=2.5, kind="csi", floor_id="rdc")
            ],
            timestamp=10.0 + idx * 0.5,
        )
    assert len(targets) == 1
    assert targets[0]["floor_id"] == "rdc"
    assert targets[0]["z"] == pytest.approx(0.0)

    # 2. Spurious link directly above on etage_1 (no stair/door) must NOT cause floor jump or ghost target.
    for idx in range(2):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            floors=floors,
            stairs=stairs,
            radio_links=[
                RadioLink("rdc_hold", (1.6, 1.5), (2.4, 2.5), intensity=2.5, kind="csi", floor_id="rdc"),
                RadioLink("etage_bleed", (1.7, 1.6), (2.3, 2.4), intensity=1.8, kind="csi", floor_id="etage_1"),
            ],
            timestamp=11.0 + idx * 0.5,
        )
    assert len(targets) == 1
    assert targets[0]["floor_id"] == "rdc"
    assert targets[0]["z"] == pytest.approx(0.0)

    # 3. Walk to stair portal (8.0, 4.5) on RDC, then transition up to etage_1.
    for x_step, y_step, fl, ts in (
        (4.5, 3.0, "rdc", 12.0),
        (6.8, 4.0, "rdc", 12.5),
        (7.9, 4.4, "rdc", 13.0),
        (8.0, 4.5, "etage_1", 13.5),
        (7.6, 4.2, "etage_1", 14.0),
    ):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            floors=floors,
            stairs=stairs,
            radio_links=[
                RadioLink(
                    "walk_stair",
                    (x_step - 0.3, y_step - 0.3),
                    (x_step + 0.3, y_step + 0.3),
                    intensity=2.6,
                    kind="csi",
                    floor_id=fl,
                )
            ],
            timestamp=ts,
        )
    assert len(targets) == 1
    assert targets[0]["id"] == "person_1"
    assert targets[0]["floor_id"] == "etage_1"
    assert targets[0]["z"] == pytest.approx(2.7)
    assert targets[0]["area_id"] == "chambre"

    # 4. Walk down to RDC via stair, then open cellar door -> transition to cave (z=-2.7).
    for fl, ts in (("rdc", 14.5), ("rdc", 15.0)):
        targets = tracker.step(
            bounds=bounds,
            rooms=rooms,
            floors=floors,
            stairs=stairs,
            radio_links=[
                RadioLink("down_rdc", (7.7, 4.2), (8.2, 4.7), intensity=2.5, kind="csi", floor_id=fl)
            ],
            timestamp=ts,
        )
    assert targets[0]["floor_id"] == "rdc"

    cellar_door = DoorEvent(
        door_id="binary_sensor.porte_cave",
        is_open=True,
        last_opened_ts=15.5,
        position=(7.5, 4.0),
        area_ids=("salon", "atelier_cave"),
        floor_ids=("rdc", "cave"),
        radius_m=1.5,
    )
    targets = tracker.step(
        bounds=bounds,
        rooms=rooms,
        floors=floors,
        stairs=stairs,
        radio_links=[
            RadioLink("to_cave", (7.2, 3.7), (7.8, 4.3), intensity=2.6, kind="csi", floor_id="cave")
        ],
        door_events=[cellar_door],
        timestamp=15.5,
    )
    assert len(targets) == 1
    assert targets[0]["floor_id"] == "cave"
    assert targets[0]["z"] == pytest.approx(-2.7)
    assert targets[0]["area_id"] == "atelier_cave"


def test_auto_room_generation_anti_stacking_and_dynamic_fusion() -> None:
    rooms = [
        {"area_id": "salon", "name": "Salon", "floor_id": "rdc"},
        {"area_id": "cuisine", "name": "Cuisine", "floor_id": "rdc"},
        {"area_id": "chambre", "name": "Chambre", "floor_id": "etage_1"},
    ]
    generated = generate_initial_room_layouts(rooms)
    by_area = {r["area_id"]: r for r in generated}
    bounds = compute_plan_bounds(generated)
    assert bounds["width_m"] >= 8.0
    assert bounds["height_m"] >= 3.5

    for area_id, room in by_area.items():
        poly = room["polygon"]
        assert len(poly) == 5
        assert poly[0] == poly[-1]
        bbox = polygon_bbox(poly)
        assert bbox is not None
        assert bbox[0] > 0.0 and bbox[1] > 0.0
        assert bbox[0] + bbox[2] <= bounds["width_m"]
        assert bbox[1] + bbox[3] <= bounds["height_m"]

    # RDC rooms on the same floor must not overlap each other.
    s_box = polygon_bbox(by_area["salon"]["polygon"])
    c_box = polygon_bbox(by_area["cuisine"]["polygon"])
    assert s_box is not None and c_box is not None
    assert (
        s_box[0] + s_box[2] <= c_box[0]
        or c_box[0] + c_box[2] <= s_box[0]
        or s_box[1] + s_box[3] <= c_box[1]
        or c_box[1] + c_box[3] <= s_box[1]
    )

    # Anti-stacking: nodes inside same room get offset, unanchored nodes never stack at (0, 0).
    placed = place_nodes_with_rooms_and_overrides(
        ["prise_s1", "prise_s2", "prise_orphan_1", "prise_orphan_2", "prise_orphan_3"],
        rooms=generated,
        node_areas={"prise_s1": "salon", "prise_s2": "salon"},
        resolved_node_floors={
            "prise_s1": "rdc",
            "prise_s2": "rdc",
            "prise_orphan_1": None,
            "prise_orphan_2": None,
            "prise_orphan_3": None,
        },
    )
    assert placed["prise_s1"] != placed["prise_s2"]
    for nid in ("prise_s1", "prise_s2"):
        px, py = placed[nid]
        assert s_box[0] < px < s_box[0] + s_box[2]
        assert s_box[1] < py < s_box[1] + s_box[3]

    orphan_coords = [placed["prise_orphan_1"], placed["prise_orphan_2"], placed["prise_orphan_3"]]
    assert len(set(orphan_coords)) == 3
    for ox, oy in orphan_coords:
        assert (ox, oy) != (0.0, 0.0)
        assert ox > 0.0 and oy > 0.0

    # Dynamic fusion in LiveIngestionPipeline preserves room_layouts/node_positions while updating walls & occupancy.
    pipeline = LiveIngestionPipeline(particle_count=120, seed=7)
    pipeline.set_layout_overrides(
        {
            "room_layouts": {
                "salon": {
                    "name": "Salon",
                    "floor_id": "rdc",
                    "x": 1.0,
                    "y": 1.0,
                    "width_m": 4.5,
                    "height_m": 4.0,
                    "polygon": [[1.0, 1.0], [5.5, 1.0], [5.5, 5.0], [1.0, 5.0], [1.0, 1.0]],
                }
            },
            "node_positions": {"Prise_Buanderie": {"x": 2.0, "y": 2.5}},
        }
    )
    snap = pipeline.ingest(
        {
            "floors": [
                {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
                {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
            ],
            "rooms": rooms,
            "nodes": [
                {"id": "Prise_Buanderie", "area_id": "cuisine", "floor_id": "rdc"},
                {"id": "Prise_télé", "area_id": "salon", "floor_id": "rdc"},
                {"id": "Prise_Orpheline", "area_id": None, "floor_id": None},
            ],
            "lqi_matrix": {"Prise_Buanderie|Prise_télé": 30},
            "csi_samples": {"sensor.esp_salon_csi": 0.45},
            "plug_states": [{"entity_id": "sensor.prise_tele_power", "area_id": "salon", "power_w": 85.0}],
            "timestamp": 200.0,
        }
    )
    snap_rooms = {r["area_id"]: r for r in snap["rooms"]}
    assert snap_rooms["salon"]["width_m"] == pytest.approx(4.5)
    assert snap_rooms["cuisine"]["polygon"][0][0] > 0.0
    snap_nodes = {n["id"]: n for n in snap["nodes"]}
    assert (snap_nodes["Prise_Buanderie"]["x"], snap_nodes["Prise_Buanderie"]["y"]) == pytest.approx(
        (2.0, 2.5)
    )
    assert (snap_nodes["Prise_Orpheline"]["x"], snap_nodes["Prise_Orpheline"]["y"]) != (0.0, 0.0)
    assert len(snap["inferred_walls"]) >= 1
    assert any(t.get("area_id") == "salon" for t in snap["targets"])


def test_room_layouts_and_node_positions_persistence(tmp_path: Path) -> None:
    async def _run() -> None:
        engine_layout_path = tmp_path / "layout_overrides.json"
        ha_layout_path = tmp_path / "ha_layout.json"

        pipeline = LiveIngestionPipeline(particle_count=100, seed=11)
        server_box: dict[str, EchoMapEngineServer] = {}

        def _on_ingest(payload: dict[str, Any]) -> dict[str, Any]:
            snap = pipeline.ingest(payload)
            server_box["srv"].update_snapshot(snap)
            return {"status": "ingested"}

        def _on_layout_saved(saved: dict[str, Any]) -> None:
            snap = pipeline.set_layout_overrides(saved)
            server_box["srv"].update_snapshot(snap)

        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=engine_layout_path,
            on_layout_saved=_on_layout_saved,
            on_ingest=_on_ingest,
        )
        server_box["srv"] = server
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"

        try:
            await asyncio.to_thread(
                _http_json,
                f"{base_url}/ingest",
                method="POST",
                payload={
                    "floors": [{"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0}],
                    "rooms": [{"area_id": "salon", "name": "Salon", "floor_id": "rdc"}],
                    "nodes": [{"id": "Prise_télé", "area_id": "salon", "floor_id": "rdc"}],
                    "timestamp": 100.0,
                },
            )

            hass = types.SimpleNamespace(
                data={},
                config=types.SimpleNamespace(path=lambda *parts: ""),
            )
            hub = EchoMapHub(
                hass,
                engine_url=base_url,
                layout_storage_path=ha_layout_path,
            )
            hass.data[DOMAIN] = {DATA_HUB: hub}
            admin_conn = _FakeConnection(is_admin=True)

            room_layouts = {
                "salon": {
                    "name": "Salon",
                    "floor_id": "rdc",
                    "x": 2.0,
                    "y": 1.5,
                    "width_m": 5.5,
                    "height_m": 4.2,
                    "polygon": [[2.0, 1.5], [7.5, 1.5], [7.5, 5.7], [2.0, 5.7], [2.0, 1.5]],
                }
            }
            node_positions = {"Prise_télé": {"x": 3.4, "y": 2.8}}

            await ws_save_layout(
                hass,
                admin_conn,
                {
                    "id": 2,
                    "type": "echomap/save_layout",
                    "room_layouts": room_layouts,
                    "node_positions": node_positions,
                },
            )
            assert admin_conn.messages[0][1]["result"]["saved"] is True

            persisted = json.loads(engine_layout_path.read_text(encoding="utf-8"))
            assert persisted["room_layouts"]["salon"]["width_m"] == pytest.approx(5.5)
            assert persisted["node_positions"]["Prise_télé"] == {"x": 3.4, "y": 2.8}

            _, snap_after = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert snap_after["rooms"][0]["width_m"] == pytest.approx(5.5)
            assert snap_after["nodes"][0]["x"] == pytest.approx(3.4)
            assert snap_after["nodes"][0]["y"] == pytest.approx(2.8)

            # Incremental POST /layout merges into existing room_layouts/node_positions.
            _, post_resp = await asyncio.to_thread(
                _http_json,
                f"{base_url}/layout",
                method="POST",
                payload={"node_positions": {"Prise_Buanderie": {"x": 6.2, "y": 3.1}}},
            )
            assert "Prise_télé" in post_resp["layout"]["node_positions"]
            assert "Prise_Buanderie" in post_resp["layout"]["node_positions"]
            await hub.async_stop()
        finally:
            await server.stop()

        reloaded = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=engine_layout_path,
        )
        assert "salon" in reloaded.layout_overrides["room_layouts"]
        assert reloaded.layout_overrides["node_positions"]["Prise_télé"] == {"x": 3.4, "y": 2.8}

    asyncio.run(_run())


def test_z2m_mqtt_networkmap_name_resolution_and_lqi_fallback(tmp_path: Path) -> None:
    async def _run() -> None:
        raw_networkmap = {
            "data": {
                "type": "raw",
                "value": {
                    "nodes": [
                        {
                            "ieeeAddr": "0x00158d000001",
                            "friendlyName": "Prise_Buanderie",
                            "type": "Router",
                            "powerSource": "Mains",
                        },
                        {
                            "ieeeAddr": "0x00158d000002",
                            "friendlyName": "prise_tele",
                            "type": "Router",
                            "powerSource": "Mains",
                        },
                    ],
                    "links": [
                        {
                            "source": {"ieeeAddr": "0x00158d000001"},
                            "target": {"ieeeAddr": "0x00158d000002"},
                            "lqi": 148,
                        }
                    ],
                },
            }
        }
        topo_snap = parse_z2m_networkmap(json.dumps(raw_networkmap))
        known_nodes = [
            {"id": "Prise_Buanderie", "name": "Prise_Buanderie", "entity_id": "sensor.prise_buanderie_power"},
            {"id": "Prise_télé", "name": "Prise_télé", "ieee": "0x00158d000002", "entity_id": "sensor.prise_tele_power"},
        ]
        resolved = resolve_lqi_matrix_by_device_name(topo_snap, known_nodes=known_nodes)
        assert resolved == {("Prise_Buanderie", "Prise_télé"): pytest.approx(148.0)}

        # Non-blocking HA MQTT networkmap collection + hub POST /ingest.
        mqtt_subs: dict[str, Any] = {}
        mqtt_pubs: list[tuple[str, str]] = []

        async def _async_subscribe(topic: str, cb: Any) -> Any:
            mqtt_subs[topic] = cb
            return lambda: mqtt_subs.pop(topic, None)

        async def _async_publish_service(domain: str, service: str, data: dict[str, Any]) -> None:
            mqtt_pubs.append((data["topic"], data["payload"]))

        states = _FakeStatesManager(
            [
                _FakeState("sensor.prise_buanderie_power", "12.0", {"linkquality": 180}),
                _FakeState("sensor.prise_tele_power", "60.0", {"linkquality": 120}),
            ]
        )
        hass = types.SimpleNamespace(
            data={"mqtt": {"async_subscribe": _async_subscribe}},
            states=states,
            services=types.SimpleNamespace(async_call=_async_publish_service),
            config=types.SimpleNamespace(path=lambda *parts: ""),
        )

        pushed: list[dict[str, Any]] = []
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_ingest=lambda payload: pushed.append(dict(payload)) or {"status": "ingested"},
        )
        await server.start()
        try:
            hub = EchoMapHub(
                hass,
                engine_url=f"http://127.0.0.1:{server.bound_port}",
                layout_storage_path=tmp_path / "ha_layout.json",
            )
            hub._discovered_context = {"nodes": known_nodes, "rooms": [], "floors": []}

            collector = ZigbeeTopologyCollector(
                hass=hass,
                z2m_base_topic="z2m_home",
                known_nodes_provider=lambda: hub.discovered_context.get("nodes", []),
            )
            await collector.async_start()
            assert "z2m_home/bridge/response/networkmap" in mqtt_subs

            # Before MQTT response arrives, fallback uses linkquality entity attributes.
            await hub.async_push_topology(collector, force=True)
            assert mqtt_pubs == [
                ("z2m_home/bridge/request/networkmap", '{"type": "raw", "routes": false}')
            ]
            assert any("lqi_matrix" in p for p in pushed)
            assert "Prise_Buanderie|Prise_télé" in pushed[-1]["lqi_matrix"]

            # When networkmap response arrives asynchronously, collector parses and serves it.
            mqtt_subs["z2m_home/bridge/response/networkmap"](
                types.SimpleNamespace(payload=json.dumps(raw_networkmap))
            )
            await hub.async_push_topology(collector, force=True)
            assert pushed[-1]["lqi_matrix"] == {"Prise_Buanderie|Prise_télé": 148.0}

            # Direct fallback check with _linkquality sensor entities.
            fb = collect_z2m_linkquality_fallback(hass, known_nodes=known_nodes)
            assert len(fb.links) == 1
            collector.stop()
            await hub.async_stop()
        finally:
            await server.stop()

    asyncio.run(_run())
