"""EchoMap Engine entrypoint (Phase 1–4 server, demo simulator & tracking)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import signal
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:
    from .calibration import CalibrationManager
    from .map_solver import (
        RadioPropagationModel,
        build_spatial_map,
        compute_plan_bounds,
        generate_initial_room_layouts,
        infer_walls,
        normalize_floors,
        place_nodes_with_rooms_and_overrides,
        resolve_node_floors,
        solve_node_positions,
    )
    from .particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from .server import (
        DEFAULT_LAYOUT_OVERRIDES_PATH,
        EchoMapEngineServer,
        load_layout_overrides,
    )
    from .walkthrough import WalkthroughSession
except ImportError:
    from calibration import CalibrationManager
    from map_solver import (
        RadioPropagationModel,
        build_spatial_map,
        compute_plan_bounds,
        generate_initial_room_layouts,
        infer_walls,
        normalize_floors,
        place_nodes_with_rooms_and_overrides,
        resolve_node_floors,
        solve_node_positions,
    )
    from particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from server import (
        DEFAULT_LAYOUT_OVERRIDES_PATH,
        EchoMapEngineServer,
        load_layout_overrides,
    )
    from walkthrough import WalkthroughSession

OPTIONS_PATH = Path("/data/options.json")
DEFAULT_OPTIONS: dict[str, Any] = {
    "mode": "demo",
    "port": 8765,
    "zigbee_source": "auto",
    "z2m_base_topic": "zigbee2mqtt",
    "lqi_poll_interval_seconds": 900,
    "update_hz": 2.0,
    "particle_count": 200,
    "log_level": "info",
}

_LOGGER = logging.getLogger("echomap_engine")


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(low, min(high, parsed))


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


def load_options(options_path: Path = OPTIONS_PATH) -> dict[str, Any]:
    """Load add-on options from /data/options.json with safe defaults & legacy fallback."""
    options = dict(DEFAULT_OPTIONS)
    raw: dict[str, Any] | None = None
    if options_path.exists():
        try:
            loaded = json.loads(options_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
                options.update(loaded)
        except (OSError, json.JSONDecodeError) as err:
            _LOGGER.warning("Unable to read %s (%s); using defaults.", options_path, err)

    # Backward compatibility: legacy config used boolean `demo_mode`.
    if raw is not None and "mode" not in raw and "demo_mode" in raw:
        options["mode"] = "demo" if bool(raw["demo_mode"]) else "live"

    mode_str = str(options.get("mode", "demo")).strip().lower()
    if mode_str not in {"demo", "live"}:
        mode_str = "demo"
    options["mode"] = mode_str
    options["demo_mode"] = mode_str == "demo"

    options["port"] = _clamp_int(options.get("port"), 1024, 65535, 8765)
    zigbee_source = str(options.get("zigbee_source", "auto")).strip().lower()
    if zigbee_source not in {"auto", "zha", "zigbee2mqtt", "none"}:
        zigbee_source = "auto"
    options["zigbee_source"] = zigbee_source
    options["z2m_base_topic"] = (
        str(options.get("z2m_base_topic") or "zigbee2mqtt").strip() or "zigbee2mqtt"
    )
    options["lqi_poll_interval_seconds"] = _clamp_int(
        options.get("lqi_poll_interval_seconds"), 60, 86400, 900
    )
    options["update_hz"] = _clamp_float(options.get("update_hz"), 0.5, 10.0, 2.0)
    options["particle_count"] = _clamp_int(options.get("particle_count"), 50, 1000, 200)
    log_level = str(options.get("log_level", "info")).strip().lower()
    if log_level not in {"debug", "info", "warning", "error"}:
        log_level = "info"
    options["log_level"] = log_level
    return options


def configure_logging(level_name: str) -> None:
    """Configure root and engine logger levels from add-on options."""
    level = getattr(logging, str(level_name).upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logging.getLogger().setLevel(level)
    _LOGGER.setLevel(level)


def _floor_elevation_map(floors: Sequence[Mapping[str, Any]] | None) -> dict[str, float]:
    return {
        f["floor_id"]: float(f["elevation_m"])
        for f in normalize_floors(floors)
    }


def _enrich_room_3d(
    room: Mapping[str, Any],
    elev_by_floor: Mapping[str, float],
) -> dict[str, Any]:
    item = dict(room)
    raw_fid = item.get("floor_id")
    fid = str(raw_fid).strip() if raw_fid else None
    item["floor_id"] = fid
    if "z" not in item or item["z"] is None:
        item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
    else:
        try:
            item["z"] = round(float(item["z"]), 3)
        except (TypeError, ValueError):
            item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
    return item


def _enrich_wall_3d(
    wall: Mapping[str, Any],
    elev_by_floor: Mapping[str, float],
) -> dict[str, Any]:
    item = dict(wall)
    raw_fid = item.get("floor_id")
    fid = str(raw_fid).strip() if raw_fid else None
    item["floor_id"] = fid
    if "z" not in item or item["z"] is None:
        item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
    else:
        try:
            item["z"] = round(float(item["z"]), 3)
        except (TypeError, ValueError):
            item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
    return item


def _enrich_node_3d(
    node: Mapping[str, Any],
    elev_by_floor: Mapping[str, float],
    overrides: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    item = dict(node)
    nid = str(item.get("id") or "")
    ha_floor = item.get("ha_floor_id", item.get("floor_id"))
    ha_floor_norm = str(ha_floor).strip() if ha_floor else None
    if overrides and nid in overrides and str(overrides[nid]).strip():
        fid: str | None = str(overrides[nid]).strip()
    else:
        fid = ha_floor_norm
    item["floor_id"] = fid
    item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
    return item


def compute_map_snapshot(
    ftm_distances: Mapping[tuple[str, str], float] | None = None,
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    node_ids: Iterable[str] | None = None,
    model: RadioPropagationModel | None = None,
    walkthrough: WalkthroughSession | None = None,
    previous_positions: Mapping[str, tuple[float, float]] | None = None,
    floors: Sequence[Mapping[str, Any]] | None = None,
    node_floors: Mapping[str, str | None] | None = None,
    node_floor_overrides: Mapping[str, str | None] | None = None,
    stairs: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute a 2D/3D spatial map dictionary from FTM distances, LQI, floors, and rooms."""
    snapshot = build_spatial_map(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        node_ids=node_ids,
        model=model,
        previous_positions=previous_positions,
        floors=floors,
        node_floors=node_floors,
        node_floor_overrides=node_floor_overrides,
        stairs=stairs,
    ).to_dict()
    if walkthrough is not None:
        rooms = walkthrough.to_room_dicts()
        if "floors" in snapshot:
            elev_by_floor = _floor_elevation_map(snapshot.get("floors"))
            rooms = [_enrich_room_3d(r, elev_by_floor) for r in rooms]
        snapshot["rooms"] = rooms
    return snapshot


def step_tracking(
    tracker: ParticleTracker | None = None,
    *,
    map_snapshot: Mapping[str, Any] | None = None,
    bounds: Mapping[str, Any] | None = None,
    rooms: Sequence[Mapping[str, Any]] | None = None,
    inferred_walls: Sequence[Any] | None = None,
    node_positions: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    radio_links: Sequence[Any] | None = None,
    csi_links: Mapping[tuple[str, str], float] | None = None,
    zigbee_links: Mapping[tuple[str, str], float] | None = None,
    radio_observations: Mapping[str, Any] | None = None,
    door_events: Sequence[Any] | None = None,
    power_plugs: Sequence[Any] | None = None,
    breathing_by_area: Mapping[str, float] | None = None,
    floors: Sequence[Mapping[str, Any]] | None = None,
    stairs: Sequence[Mapping[str, Any]] | None = None,
    node_floor_overrides: Mapping[str, str] | None = None,
    unassigned_nodes: Sequence[str] | None = None,
    all_residents_away: bool = False,
    timestamp: float | None = None,
) -> dict[str, Any]:
    """Run one particle-filter tracking step and return the full map snapshot."""
    active_tracker = tracker if tracker is not None else ParticleTracker()
    snapshot_map = map_snapshot or {}

    raw_bounds = bounds if bounds is not None else snapshot_map.get("bounds") or {}
    normalized_bounds = {
        "width_m": round(float(raw_bounds.get("width_m", 0.0) or 0.0), 3),
        "height_m": round(float(raw_bounds.get("height_m", 0.0) or 0.0), 3),
    }

    raw_rooms = rooms if rooms is not None else snapshot_map.get("rooms") or []
    normalized_rooms = [dict(room) for room in raw_rooms]

    raw_walls = (
        inferred_walls
        if inferred_walls is not None
        else snapshot_map.get("inferred_walls") or []
    )
    normalized_walls = [
        wall.to_dict() if hasattr(wall, "to_dict") else dict(wall)
        for wall in raw_walls
    ]

    resolved_nodes = (
        node_positions
        if node_positions is not None
        else snapshot_map.get("nodes")
    )
    resolved_floors = (
        normalize_floors(floors)
        if floors is not None
        else (
            normalize_floors(snapshot_map.get("floors"))
            if "floors" in snapshot_map
            else None
        )
    )
    resolved_stairs = (
        [dict(s) for s in stairs if isinstance(s, Mapping)]
        if stairs is not None
        else (
            [dict(s) for s in (snapshot_map.get("stairs") or []) if isinstance(s, Mapping)]
            if "stairs" in snapshot_map
            else None
        )
    )
    resolved_overrides = (
        dict(node_floor_overrides)
        if node_floor_overrides is not None
        else (
            dict(snapshot_map.get("node_floor_overrides") or {})
            if "node_floor_overrides" in snapshot_map
            else None
        )
    )

    multifloor_active = bool(
        resolved_floors is not None
        or resolved_stairs is not None
        or resolved_overrides is not None
        or unassigned_nodes is not None
        or any(isinstance(r, Mapping) and ("floor_id" in r or "z" in r) for r in normalized_rooms)
        or any(isinstance(w, Mapping) and ("floor_id" in w or "z" in w) for w in normalized_walls)
    )

    resolved_ts = float(time.time() if timestamp is None else timestamp)

    targets = active_tracker.step(
        bounds=normalized_bounds,
        rooms=normalized_rooms,
        inferred_walls=normalized_walls,
        node_positions=resolved_nodes,
        radio_links=radio_links,
        csi_links=csi_links,
        zigbee_links=zigbee_links,
        radio_observations=radio_observations,
        door_events=door_events,
        power_plugs=power_plugs,
        breathing_by_area=breathing_by_area,
        floors=resolved_floors,
        stairs=resolved_stairs,
        all_residents_away=all_residents_away,
        timestamp=resolved_ts,
    )

    if not multifloor_active:
        return {
            "timestamp": resolved_ts,
            "bounds": normalized_bounds,
            "rooms": normalized_rooms,
            "inferred_walls": normalized_walls,
            "targets": targets,
        }

    elev_by_floor = _floor_elevation_map(resolved_floors)
    overrides_dict = resolved_overrides or {}
    enriched_rooms = [_enrich_room_3d(r, elev_by_floor) for r in normalized_rooms]
    enriched_walls = [_enrich_wall_3d(w, elev_by_floor) for w in normalized_walls]

    enriched_nodes: list[dict[str, Any]] = []
    if isinstance(resolved_nodes, Sequence) and not isinstance(resolved_nodes, (str, bytes)):
        enriched_nodes = [
            _enrich_node_3d(n, elev_by_floor, overrides_dict)
            for n in resolved_nodes
            if isinstance(n, Mapping)
        ]
    elif isinstance(resolved_nodes, Mapping):
        for nid, pos in sorted(resolved_nodes.items()):
            if isinstance(pos, (tuple, list)) and len(pos) >= 2:
                node_dict: dict[str, Any] = {
                    "id": str(nid),
                    "x": round(float(pos[0]), 3),
                    "y": round(float(pos[1]), 3),
                }
                enriched_nodes.append(_enrich_node_3d(node_dict, elev_by_floor, overrides_dict))

    computed_unassigned = (
        sorted(str(n) for n in unassigned_nodes)
        if unassigned_nodes is not None
        else sorted(
            str(n["id"])
            for n in enriched_nodes
            if n.get("id") and not n.get("floor_id")
        )
    )

    enriched_targets: list[dict[str, Any]] = []
    for t in targets:
        t_item = dict(t)
        fid = t_item.get("floor_id")
        if "z" not in t_item:
            t_item["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
        t_item.setdefault("detected_by", [])
        t_item.setdefault("primary_sensor", None)
        enriched_targets.append(t_item)

    return {
        "timestamp": resolved_ts,
        "bounds": normalized_bounds,
        "floors": resolved_floors or [],
        "stairs": resolved_stairs or [],
        "node_floor_overrides": overrides_dict,
        "unassigned_nodes": computed_unassigned,
        "nodes": enriched_nodes,
        "rooms": enriched_rooms,
        "inferred_walls": enriched_walls,
        "targets": enriched_targets,
    }


class DemoScenarioSimulator:
    """Simulated 3-floor (Cave, RDC, 1er étage), stair-linked demo scenario."""

    def __init__(
        self,
        *,
        num_targets: int = 2,
        tick_hz: float = 2.0,
        particle_count: int = 200,
        seed: int = 42,
    ) -> None:
        self.num_targets = max(1, min(2, int(num_targets)))
        self.tick_hz = _clamp_float(tick_hz, 0.5, 10.0, 2.0)
        self.particle_count = _clamp_int(particle_count, 50, 1000, 200)
        self._bounds = {"width_m": 11.5, "height_m": 4.8}
        self._floors: list[dict[str, Any]] = [
            {"floor_id": "cave", "name": "Cave", "level": -1, "elevation_m": -2.7},
            {"floor_id": "rdc", "name": "RDC", "level": 0, "elevation_m": 0.0},
            {"floor_id": "etage_1", "name": "1er étage", "level": 1, "elevation_m": 2.7},
        ]
        self._stairs: list[dict[str, Any]] = [
            {
                "id": "stair_cave_rdc",
                "x": 5.6,
                "y": 3.9,
                "from_floor": "cave",
                "to_floor": "rdc",
                "radius_m": 1.4,
            },
            {
                "id": "stair_rdc_etage1",
                "x": 5.6,
                "y": 3.9,
                "from_floor": "rdc",
                "to_floor": "etage_1",
                "radius_m": 1.4,
            },
        ]
        self._node_floor_overrides: dict[str, str] = {}
        self._rooms: list[dict[str, Any]] = [
            {
                "area_id": "atelier_cave",
                "name": "Atelier Cave",
                "floor_id": "cave",
                "z": -2.7,
                "polygon": [[0.0, 0.0], [7.0, 0.0], [7.0, 4.8], [0.0, 4.8], [0.0, 0.0]],
            },
            {
                "area_id": "salon",
                "name": "Salon",
                "floor_id": "rdc",
                "z": 0.0,
                "polygon": [[0.0, 0.0], [6.2, 0.0], [6.2, 4.8], [0.0, 4.8], [0.0, 0.0]],
            },
            {
                "area_id": "cuisine",
                "name": "Cuisine",
                "floor_id": "rdc",
                "z": 0.0,
                "polygon": [[6.2, 0.0], [11.5, 0.0], [11.5, 4.8], [6.2, 4.8], [6.2, 0.0]],
            },
            {
                "area_id": "chambre",
                "name": "Chambre",
                "floor_id": "etage_1",
                "z": 2.7,
                "polygon": [[0.0, 0.0], [6.2, 0.0], [6.2, 4.8], [0.0, 4.8], [0.0, 0.0]],
            },
            {
                "area_id": "bureau",
                "name": "Bureau",
                "floor_id": "etage_1",
                "z": 2.7,
                "polygon": [[6.2, 0.0], [11.5, 0.0], [11.5, 4.8], [6.2, 4.8], [6.2, 0.0]],
            },
        ]
        self._walls: list[dict[str, Any]] = [
            {
                "id": "wall_salon_cuisine",
                "from": [6.2, 0.0],
                "to": [6.2, 3.1],
                "attenuation_db": 18.5,
                "type": "load_bearing",
                "area_ids": ["salon", "cuisine"],
                "floor_id": "rdc",
                "z": 0.0,
            },
            {
                "id": "wall_chambre_bureau",
                "from": [6.2, 0.0],
                "to": [6.2, 3.1],
                "attenuation_db": 14.0,
                "type": "partition",
                "area_ids": ["chambre", "bureau"],
                "floor_id": "etage_1",
                "z": 2.7,
            },
        ]
        self._nodes: list[dict[str, Any]] = [
            {"id": "prise_cave_1", "x": 1.0, "y": 1.0, "ha_floor_id": "cave", "floor_id": "cave", "z": -2.7},
            {"id": "prise_cave_2", "x": 5.4, "y": 3.8, "ha_floor_id": "cave", "floor_id": "cave", "z": -2.7},
            {"id": "esp_salon_1", "x": 0.8, "y": 0.8, "ha_floor_id": "rdc", "floor_id": "rdc", "z": 0.0},
            {"id": "esp_salon_2", "x": 5.4, "y": 4.0, "ha_floor_id": "rdc", "floor_id": "rdc", "z": 0.0},
            {"id": "esp_cuisine_1", "x": 6.9, "y": 0.8, "ha_floor_id": "rdc", "floor_id": "rdc", "z": 0.0},
            {"id": "esp_cuisine_2", "x": 10.7, "y": 4.0, "ha_floor_id": "rdc", "floor_id": "rdc", "z": 0.0},
            {"id": "prise_etage_1", "x": 1.2, "y": 1.2, "ha_floor_id": "etage_1", "floor_id": "etage_1", "z": 2.7},
            {"id": "prise_etage_2", "x": 5.4, "y": 3.8, "ha_floor_id": "etage_1", "floor_id": "etage_1", "z": 2.7},
            {"id": "prise_sans_etage", "x": 8.5, "y": 3.6, "ha_floor_id": None, "floor_id": None, "z": 0.0},
        ]
        self._tracker = ParticleTracker(
            num_particles=self.particle_count,
            csi_only_spawn_confirm_steps=1,
            seed=seed,
        )
        self._step_idx = 0
        self._known_people: list[dict[str, Any]] = [
            {
                "id": "person.alice",
                "entity_id": "person.alice",
                "name": "Alice",
                "state": "home",
                "trackers": ["device_tracker.alice_phone"],
                "last_changed": None,
            },
            {
                "id": "person.bob",
                "entity_id": "person.bob",
                "name": "Bob",
                "state": "not_home",
                "trackers": ["device_tracker.bob_phone"],
                "last_changed": None,
            },
        ]
        self._entry_door_sensors: list[str] = ["binary_sensor.front_door"]

    def set_layout_overrides(self, overrides: Mapping[str, Any]) -> None:
        """Apply persisted floor, stair, room_layouts, node_positions, or node_floor_overrides updates."""
        if not isinstance(overrides, Mapping):
            return
        if isinstance(overrides.get("floors"), list) and overrides["floors"]:
            self._floors = normalize_floors(overrides["floors"])
        if isinstance(overrides.get("stairs"), list):
            self._stairs = [dict(s) for s in overrides["stairs"] if isinstance(s, Mapping)]
        if isinstance(overrides.get("node_floor_overrides"), Mapping):
            self._node_floor_overrides = {
                str(k).strip(): str(v).strip()
                for k, v in overrides["node_floor_overrides"].items()
                if str(k).strip() and v is not None and str(v).strip()
            }
        if isinstance(overrides.get("room_layouts"), Mapping):
            elev_by_floor = _floor_elevation_map(self._floors)
            merged_rooms = generate_initial_room_layouts(
                self._rooms,
                room_layouts=overrides["room_layouts"],
            )
            self._rooms = [_enrich_room_3d(r, elev_by_floor) for r in merged_rooms]
        if isinstance(overrides.get("node_positions"), Mapping):
            pos_map = overrides["node_positions"]
            by_id: dict[str, dict[str, Any]] = {
                str(n["id"]): dict(n)
                for n in self._nodes
                if isinstance(n, Mapping) and n.get("id")
            }
            for raw_nid, raw_pos in pos_map.items():
                nid = str(raw_nid or "").strip()
                if not nid or not isinstance(raw_pos, Mapping):
                    continue
                try:
                    nx = round(float(raw_pos["x"]), 3)
                    ny = round(float(raw_pos["y"]), 3)
                except (KeyError, TypeError, ValueError):
                    continue
                if not (math.isfinite(nx) and math.isfinite(ny)):
                    continue
                if nid in by_id:
                    by_id[nid]["x"] = nx
                    by_id[nid]["y"] = ny
                else:
                    by_id[nid] = {
                        "id": nid,
                        "x": nx,
                        "y": ny,
                        "ha_floor_id": None,
                        "floor_id": self._node_floor_overrides.get(nid),
                        "z": 0.0,
                    }
            self._nodes = list(by_id.values())
        if isinstance(overrides.get("inferred_walls"), list):
            elev_by_floor = _floor_elevation_map(self._floors)
            self._walls = [
                _enrich_wall_3d(w, elev_by_floor)
                for w in overrides["inferred_walls"]
                if isinstance(w, Mapping)
            ]
        node_xy = {
            str(n["id"]): (float(n["x"]), float(n["y"]))
            for n in self._nodes
            if isinstance(n, Mapping) and n.get("id") and "x" in n and "y" in n
        }
        computed_bounds = compute_plan_bounds(self._rooms, node_xy)
        self._bounds = {
            "width_m": max(float(self._bounds.get("width_m", 0.0)), computed_bounds["width_m"]),
            "height_m": max(float(self._bounds.get("height_m", 0.0)), computed_bounds["height_m"]),
        }

    @staticmethod
    def _demo_trajectory(step_idx: int) -> tuple[float, float, str]:
        """Periodic trajectory walking RDC -> stair -> 1er étage -> stair -> Cave -> stair -> RDC."""
        waypoints: list[tuple[float, float, str]] = [
            (2.2, 2.0, "rdc"),
            (3.0, 2.5, "rdc"),
            (3.8, 3.0, "rdc"),
            (4.6, 3.4, "rdc"),
            (5.3, 3.8, "rdc"),
            (5.6, 3.9, "rdc"),
            (5.6, 3.9, "etage_1"),
            (4.8, 3.3, "etage_1"),
            (3.6, 2.6, "etage_1"),
            (2.4, 2.0, "etage_1"),
            (3.6, 2.6, "etage_1"),
            (4.8, 3.3, "etage_1"),
            (5.6, 3.9, "etage_1"),
            (5.6, 3.9, "rdc"),
            (5.6, 3.9, "cave"),
            (4.7, 3.2, "cave"),
            (3.4, 2.4, "cave"),
            (2.2, 1.8, "cave"),
            (3.4, 2.4, "cave"),
            (4.7, 3.2, "cave"),
            (5.6, 3.9, "cave"),
            (5.6, 3.9, "rdc"),
        ]
        return waypoints[step_idx % len(waypoints)]

    def _closest_floor_nodes(
        self,
        x: float,
        y: float,
        floor_id: str,
        *,
        limit: int = 2,
    ) -> tuple[str, ...]:
        candidates: list[tuple[float, str]] = []
        for node in self._nodes:
            nid = str(node.get("id") or "").strip()
            if not nid:
                continue
            resolved_floor = (
                self._node_floor_overrides.get(nid)
                if nid in self._node_floor_overrides
                else node.get("floor_id")
            )
            if str(resolved_floor or "") != floor_id:
                continue
            try:
                dist = math.hypot(float(node["x"]) - x, float(node["y"]) - y)
            except (KeyError, TypeError, ValueError):
                continue
            candidates.append((dist, nid))
        candidates.sort(key=lambda item: (item[0], item[1]))
        return tuple(nid for _, nid in candidates[:limit])

    def next_snapshot(self, timestamp: float | None = None) -> dict[str, Any]:
        """Advance the demo simulation by one tick and return the tracking snapshot."""
        dt = 1.0 / self.tick_hz
        ts = float(time.time() if timestamp is None else timestamp)
        phase = self._step_idx * dt * 0.75
        x1, y1, floor1 = self._demo_trajectory(self._step_idx)
        self._step_idx += 1

        links: list[RadioLink] = [
            RadioLink(
                link_id="demo_target_1",
                start=(max(0.4, x1 - 0.5), max(0.4, y1 - 0.7)),
                end=(min(6.0, x1 + 0.5), min(4.5, y1 + 0.7)),
                intensity=2.4,
                kind="csi",
                floor_id=floor1,
                nodes=self._closest_floor_nodes(x1, y1, floor1, limit=2),
            )
        ]

        if self.num_targets >= 2:
            x2 = 8.85 + 1.4 * math.cos(phase * 0.65)
            y2 = 2.4 + 1.1 * math.sin(phase * 0.9)
            links.append(
                RadioLink(
                    link_id="demo_cuisine",
                    start=(max(6.6, x2 - 0.6), max(0.4, y2 - 0.8)),
                    end=(min(11.1, x2 + 0.6), min(4.4, y2 + 0.8)),
                    intensity=2.3,
                    kind="zigbee",
                    floor_id="rdc",
                    nodes=self._closest_floor_nodes(x2, y2, "rdc", limit=2),
                )
            )

        snap = step_tracking(
            self._tracker,
            bounds=self._bounds,
            rooms=self._rooms,
            inferred_walls=self._walls,
            node_positions=self._nodes,
            radio_links=links,
            floors=self._floors,
            stairs=self._stairs,
            node_floor_overrides=self._node_floor_overrides,
            timestamp=ts,
        )
        enriched_targets: list[dict[str, Any]] = []
        for idx, t in enumerate(snap.get("targets", [])):
            item = dict(t)
            if idx == 0:
                item["display_name"] = "Alice"
                item["identity_id"] = "person.alice"
                item["identity_source"] = "single_home"
            else:
                item["display_name"] = None
                item["identity_id"] = None
                item["identity_source"] = None
            enriched_targets.append(item)
        snap["targets"] = enriched_targets
        snap["known_people"] = [dict(p) for p in self._known_people]
        snap["entry_door_sensors"] = list(self._entry_door_sensors)
        snap["house_occupancy_status"] = "occupied_known"
        return snap


def _parse_pair_key(raw_key: Any) -> tuple[str, str] | None:
    """Parse a node pair from a tuple/list or delimited string ('a|b', 'a->b', 'a,b')."""
    if isinstance(raw_key, (tuple, list)) and len(raw_key) == 2:
        a, b = str(raw_key[0]).strip(), str(raw_key[1]).strip()
        return (a, b) if a and b and a != b else None
    if isinstance(raw_key, str):
        for sep in ("|", "->", ","):
            if sep in raw_key:
                parts = [part.strip() for part in raw_key.split(sep, 1)]
                if len(parts) == 2 and parts[0] and parts[1] and parts[0] != parts[1]:
                    return (parts[0], parts[1])
    return None


def _extract_numeric(raw_val: Any, keys: tuple[str, ...]) -> float | None:
    if isinstance(raw_val, Mapping):
        for key in keys:
            if key in raw_val:
                raw_val = raw_val[key]
                break
        else:
            return None
    if isinstance(raw_val, bool) or raw_val is None:
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _parse_pair_float_map(
    raw: Any,
    value_keys: tuple[str, ...],
) -> dict[tuple[str, str], float]:
    """Normalize pairwise FTM distance or Zigbee LQI inputs into {(a, b): float}."""
    parsed: dict[tuple[str, str], float] = {}
    if isinstance(raw, Mapping):
        for raw_key, raw_val in raw.items():
            pair = _parse_pair_key(raw_key)
            val = _extract_numeric(raw_val, value_keys)
            if pair is not None and val is not None:
                parsed[pair] = val
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, Mapping):
                pair = _parse_pair_key(item.get("pair") or item.get("nodes"))
                if pair is None:
                    a = str(item.get("source") or item.get("from") or item.get("a") or "").strip()
                    b = str(item.get("target") or item.get("to") or item.get("b") or "").strip()
                    if a and b and a != b:
                        pair = (a, b)
                val = _extract_numeric(item, value_keys)
                if pair is not None and val is not None:
                    parsed[pair] = val
            elif isinstance(item, (tuple, list)) and len(item) >= 3:
                pair = _parse_pair_key((item[0], item[1]))
                val = _extract_numeric(item[2], value_keys)
                if pair is not None and val is not None:
                    parsed[pair] = val
    return parsed


def _room_centroid(room: Mapping[str, Any]) -> tuple[float, float] | None:
    poly = room.get("polygon")
    if not isinstance(poly, Sequence) or isinstance(poly, (str, bytes)):
        return None
    pts: list[tuple[float, float]] = []
    for pt in poly:
        if isinstance(pt, Sequence) and len(pt) >= 2:
            try:
                pts.append((float(pt[0]), float(pt[1])))
            except (TypeError, ValueError):
                continue
    if not pts:
        return None
    return (
        sum(p[0] for p in pts) / len(pts),
        sum(p[1] for p in pts) / len(pts),
    )


def _rooms_bounds(rooms: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    xs: list[float] = []
    ys: list[float] = []
    for room in rooms:
        poly = room.get("polygon")
        if not isinstance(poly, Sequence) or isinstance(poly, (str, bytes)):
            continue
        for pt in poly:
            if isinstance(pt, Sequence) and len(pt) >= 2:
                try:
                    xs.append(float(pt[0]))
                    ys.append(float(pt[1]))
                except (TypeError, ValueError):
                    continue
    if not xs or not ys:
        return {"width_m": 0.0, "height_m": 0.0}
    return {
        "width_m": round(max(0.0, max(xs) - min(xs)), 3),
        "height_m": round(max(0.0, max(ys) - min(ys)), 3),
    }


class IdentityManager:
    """Generic resident identity matcher and empty-house state evaluator."""

    def __init__(self, correlation_window_s: float = 120.0) -> None:
        self.correlation_window_s = float(correlation_window_s)
        self._known_people: list[dict[str, Any]] = []
        self._prev_states: dict[str, str] = {}
        self._recent_arrivals: dict[str, float] = {}
        self._recent_entry_doors: dict[str, tuple[float, tuple[float, float] | None]] = {}
        self._target_identities: dict[str, tuple[str, str, str]] = {}

    @property
    def known_people(self) -> list[dict[str, Any]]:
        """Return shallow copies of known residents."""
        return [dict(p) for p in self._known_people]

    @staticmethod
    def _norm_state(raw: Any) -> str:
        text = str(raw or "").strip().lower()
        if not text or text == "unknown":
            return "unknown"
        if text == "unavailable":
            return "unavailable"
        if text == "home":
            return "home"
        if text == "not_home":
            return "not_home"
        return "not_home"

    def update_people(
        self, raw_people: Iterable[Mapping[str, Any]], timestamp: float
    ) -> None:
        """Update known residents and detect not_home -> home arrival transitions."""
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in raw_people:
            if not isinstance(raw, Mapping):
                continue
            eid = str(raw.get("entity_id") or raw.get("id") or "").strip()
            if not eid or eid in seen:
                continue
            seen.add(eid)
            state = self._norm_state(raw.get("state"))
            name = str(raw.get("name") or eid).strip() or eid
            trackers = [
                str(t).strip()
                for t in (raw.get("trackers") or ())
                if str(t or "").strip()
            ]
            entry = {
                "id": str(raw.get("id") or eid),
                "entity_id": eid,
                "name": name,
                "state": state,
                "trackers": trackers,
                "last_changed": raw.get("last_changed"),
            }
            normalized.append(entry)

            prev_state = self._prev_states.get(eid)
            if prev_state == "not_home" and state == "home":
                self._recent_arrivals[eid] = float(timestamp)
            elif state == "not_home":
                self._recent_arrivals.pop(eid, None)
                for tid, (bound_id, _, _) in list(self._target_identities.items()):
                    if bound_id == eid:
                        self._target_identities.pop(tid, None)
            self._prev_states[eid] = state

        self._known_people = normalized

    def record_door_events(
        self,
        door_events: Iterable[Mapping[str, Any]],
        timestamp: float,
        *,
        room_centroids: Mapping[str, tuple[float, float]] | None = None,
    ) -> None:
        """Record opening events only for doors explicitly flagged is_entry_door=True."""
        for door in door_events:
            if not isinstance(door, Mapping):
                continue
            if not bool(door.get("is_entry_door")):
                continue
            if not bool(door.get("is_open")):
                continue
            door_id = str(door.get("door_id") or door.get("entity_id") or "").strip()
            if not door_id:
                continue
            raw_ts = door.get("last_opened_ts", timestamp)
            try:
                open_ts = float(raw_ts)
            except (TypeError, ValueError):
                open_ts = float(timestamp)
            if not math.isfinite(open_ts):
                open_ts = float(timestamp)

            pos: tuple[float, float] | None = None
            raw_pos = door.get("position")
            if isinstance(raw_pos, (tuple, list)) and len(raw_pos) >= 2:
                try:
                    px, py = float(raw_pos[0]), float(raw_pos[1])
                    if math.isfinite(px) and math.isfinite(py):
                        pos = (px, py)
                except (TypeError, ValueError):
                    pos = None
            if pos is None and room_centroids and door.get("area_id"):
                pos = room_centroids.get(str(door["area_id"]).strip())

            self._recent_entry_doors[door_id] = (open_ts, pos)

    def all_residents_away(self) -> bool:
        """Return True only when >=1 resident is known and ALL are confirmed not_home."""
        if not self._known_people:
            return False
        return all(p["state"] == "not_home" for p in self._known_people)

    def apply(
        self, targets: Sequence[Mapping[str, Any]], timestamp: float
    ) -> tuple[list[dict[str, Any]], str]:
        """Bind resident identities to active targets and return (targets, house_status)."""
        ts = float(timestamp)
        window = self.correlation_window_s

        self._recent_arrivals = {
            pid: ats
            for pid, ats in self._recent_arrivals.items()
            if abs(ts - ats) <= window
        }
        self._recent_entry_doors = {
            did: val
            for did, val in self._recent_entry_doors.items()
            if abs(ts - val[0]) <= window
        }

        people_by_id = {p["id"]: p for p in self._known_people}
        active_tids = {
            str(t.get("id") or "")
            for t in targets
            if isinstance(t, Mapping) and t.get("id")
        }
        for tid in list(self._target_identities):
            if tid not in active_tids:
                self._target_identities.pop(tid, None)
                continue
            bound_id, _, _ = self._target_identities[tid]
            person = people_by_id.get(bound_id)
            if person is None or person["state"] != "home":
                self._target_identities.pop(tid, None)

        # Rule 2: Entry-door correlation within ±120s window.
        bound_people = {
            bound_id for (bound_id, _, _) in self._target_identities.values()
        }
        if self._recent_arrivals and self._recent_entry_doors:
            sorted_arrivals = sorted(
                self._recent_arrivals.items(), key=lambda item: item[1], reverse=True
            )
            sorted_doors = sorted(
                self._recent_entry_doors.items(),
                key=lambda item: item[1][0],
                reverse=True,
            )
            for pid, arr_ts in sorted_arrivals:
                person = people_by_id.get(pid)
                if person is None or person["state"] != "home" or pid in bound_people:
                    continue
                matched_door_pos: tuple[float, float] | None = None
                door_matched = False
                for _, (door_ts, door_pos) in sorted_doors:
                    if abs(arr_ts - door_ts) <= window:
                        door_matched = True
                        matched_door_pos = door_pos
                        break
                if not door_matched:
                    continue

                candidates = [
                    t
                    for t in targets
                    if isinstance(t, Mapping)
                    and t.get("id")
                    and (
                        str(t["id"]) not in self._target_identities
                        or self._target_identities[str(t["id"])][2] != "door_entry"
                    )
                ]
                if not candidates:
                    continue
                if matched_door_pos is not None:
                    best_target = min(
                        candidates,
                        key=lambda t: math.hypot(
                            float(t.get("x", 0.0)) - matched_door_pos[0],
                            float(t.get("y", 0.0)) - matched_door_pos[1],
                        ),
                    )
                else:
                    best_target = candidates[0]
                best_tid = str(best_target["id"])
                self._target_identities[best_tid] = (
                    pid,
                    str(person["name"]),
                    "door_entry",
                )
                bound_people.add(pid)

        # Rule 1: Single known resident at home.
        home_people = [p for p in self._known_people if p["state"] == "home"]
        if len(home_people) == 1:
            sole = home_people[0]
            sole_id = str(sole["id"])
            if sole_id not in bound_people:
                for t in targets:
                    if not isinstance(t, Mapping) or not t.get("id"):
                        continue
                    tid = str(t["id"])
                    if tid not in self._target_identities:
                        self._target_identities[tid] = (
                            sole_id,
                            str(sole["name"]),
                            "single_home",
                        )
                        bound_people.add(sole_id)
                        break

        enriched: list[dict[str, Any]] = []
        for t in targets:
            if not isinstance(t, Mapping):
                continue
            item = dict(t)
            tid = str(item.get("id") or "")
            ident = self._target_identities.get(tid)
            if ident is not None:
                item["identity_id"] = ident[0]
                item["display_name"] = ident[1]
                item["identity_source"] = ident[2]
            else:
                item["identity_id"] = None
                item["display_name"] = None
                item["identity_source"] = None
            enriched.append(item)

        # Rule 3: House occupancy status.
        if self.all_residents_away():
            status = "unknown_presence" if enriched else "empty_confirmed"
        elif home_people or any(t.get("identity_id") is not None for t in enriched):
            status = "occupied_known"
        else:
            status = "unknown"

        return enriched, status


_EXCLUDED_SYSTEM_NODE_KEYWORDS = (
    "nspanel",
    "ns_panel",
    "blueprint",
    "nextion",
    "screensaver",
    "current_page",
    "version_esphome",
    "display_mode",
    "display_current_brightness",
    "zigbee2mqtt_bridge",
    "zigbee2mqtt bridge",
    "permit_join",
    "z2m_bridge",
    "z2m bridge",
)


def _is_excluded_system_node(node_id: Any) -> bool:
    text = str(node_id or "").strip().lower()
    if not text:
        return False
    return any(kw in text for kw in _EXCLUDED_SYSTEM_NODE_KEYWORDS)


class LiveIngestionPipeline:
    """Stateful real-time ingestion pipeline for `mode == 'live'`."""

    def __init__(
        self,
        *,
        particle_count: int = 200,
        calibration_manager: CalibrationManager | None = None,
        seed: int = 42,
        csi_ttl_seconds: float = 30.0,
    ) -> None:
        self.particle_count = _clamp_int(particle_count, 50, 1000, 200)
        self._calibration = calibration_manager or CalibrationManager()
        self._tracker = ParticleTracker(
            num_particles=self.particle_count,
            csi_only_spawn_confirm_steps=1,
            seed=seed,
        )
        self._csi_ttl_seconds = max(1.0, float(csi_ttl_seconds))
        self._csi_ftm_only: bool = False
        self._csi_presence_threshold: float = 0.05
        self._csi_breathing_threshold: float = float(self._tracker.breathing_threshold)
        self._ftm_delta_threshold_m: float = 0.35
        self._lqi_delta_threshold: float = 8.0
        self._plug_power_threshold_w: float = 15.0
        self._ftm_distances: dict[tuple[str, str], float] = {}
        self._lqi_matrix: dict[tuple[str, str], float] = {}
        self._csi_links: dict[tuple[str, str], float] = {}
        self._csi_link_timestamps: dict[tuple[str, str], float] = {}
        self._csi_node_samples: dict[str, float] = {}
        self._csi_node_timestamps: dict[str, float] = {}
        self._radio_links: list[Any] = []
        self._radio_links_timestamp: float | None = None
        self._door_events: dict[str, dict[str, Any]] = {}
        self._plug_states: dict[str, dict[str, Any]] = {}
        self._rooms: list[dict[str, Any]] = []
        self._floors: list[dict[str, Any]] = []
        self._stairs: list[dict[str, Any]] = []
        self._ha_node_floors: dict[str, str | None] = {}
        self._ha_node_areas: dict[str, str | None] = {}
        self._ha_node_meta: dict[str, dict[str, Any]] = {}
        self._ha_node_ids: set[str] = set()
        self._ha_nodes_received: bool = False
        self._node_floor_overrides: dict[str, str] = {}
        self._room_layouts: dict[str, dict[str, Any]] = {}
        self._saved_node_positions: dict[str, dict[str, float]] = {}
        self._wall_overrides: list[dict[str, Any]] | None = None
        self._previous_positions: dict[str, tuple[float, float]] = {}
        self._identity_manager = IdentityManager()
        self._entry_door_sensors: list[str] = []
        self._last_map_snapshot: dict[str, Any] = {
            "bounds": {"width_m": 0.0, "height_m": 0.0},
            "nodes": [],
            "inferred_walls": [],
            "rooms": [],
        }
        self._has_data = False

    @property
    def has_data(self) -> bool:
        """Return True once at least one ingestion payload has been received."""
        return self._has_data

    def _update_doors(self, raw_doors: Any, ts: float) -> None:
        items: list[Mapping[str, Any]] = []
        if isinstance(raw_doors, Mapping):
            for key, val in raw_doors.items():
                if isinstance(val, Mapping):
                    entry = dict(val)
                    entry.setdefault("door_id", str(key))
                    items.append(entry)
                else:
                    items.append({"door_id": str(key), "state": val})
        elif isinstance(raw_doors, Sequence) and not isinstance(raw_doors, (str, bytes)):
            items = [dict(item) for item in raw_doors if isinstance(item, Mapping)]

        for item in items:
            door_id = str(item.get("door_id") or item.get("entity_id") or "").strip()
            if not door_id:
                continue
            entry = dict(item)
            entry["door_id"] = door_id
            if "is_open" not in entry:
                state_str = str(entry.get("state", "closed")).strip().lower()
                entry["is_open"] = state_str in {"on", "open", "true", "1"}
            if entry["is_open"] and "last_opened_ts" not in entry:
                entry["last_opened_ts"] = ts
            elif not entry["is_open"] and door_id in self._door_events:
                prev_ts = self._door_events[door_id].get("last_opened_ts")
                if prev_ts is not None and "last_opened_ts" not in entry:
                    entry["last_opened_ts"] = prev_ts
            self._door_events[door_id] = entry

    def _update_plugs(self, raw_plugs: Any) -> None:
        items: list[Mapping[str, Any]] = []
        if isinstance(raw_plugs, Mapping):
            for key, val in raw_plugs.items():
                if isinstance(val, Mapping):
                    entry = dict(val)
                    entry.setdefault("entity_id", str(key))
                    items.append(entry)
                else:
                    num = _extract_numeric(val, ("power_w", "power", "value"))
                    if num is not None:
                        items.append({"entity_id": str(key), "power_w": num})
        elif isinstance(raw_plugs, Sequence) and not isinstance(raw_plugs, (str, bytes)):
            items = [dict(item) for item in raw_plugs if isinstance(item, Mapping)]

        for item in items:
            entity_id = str(item.get("entity_id") or item.get("id") or "").strip()
            if not entity_id:
                continue
            entry = dict(item)
            entry["entity_id"] = entity_id
            if "area_id" not in entry or not str(entry.get("area_id") or "").strip():
                if self._rooms:
                    entry["area_id"] = str(self._rooms[0].get("area_id", "default"))
                else:
                    entry["area_id"] = "default"
            if "power_w" not in entry:
                state_str = str(entry.get("state", "")).strip().lower()
                if state_str in {"on", "true", "1"}:
                    entry["power_w"] = float(
                        entry.get("threshold_w") or self._plug_power_threshold_w
                    )
                elif state_str in {"off", "false", "0"}:
                    entry["power_w"] = 0.0
            if "threshold_w" not in entry:
                entry["threshold_w"] = self._plug_power_threshold_w
            self._plug_states[entity_id] = entry

    def _apply_detection_thresholds(self, raw_thresholds: Mapping[str, Any]) -> None:
        if "csi_ftm_only" in raw_thresholds:
            new_only = bool(raw_thresholds["csi_ftm_only"])
            if new_only != self._csi_ftm_only:
                self._csi_ftm_only = new_only
                if new_only:
                    self._lqi_matrix.clear()
                    self._plug_states.clear()
                    plug_ids = {
                        nid
                        for nid, meta in self._ha_node_meta.items()
                        if str(meta.get("kind") or "").lower() == "plug"
                    }
                    for pid in plug_ids:
                        self._ha_node_ids.discard(pid)
                        self._ha_node_areas.pop(pid, None)
                        self._ha_node_floors.pop(pid, None)
                        self._ha_node_meta.pop(pid, None)
        if "csi_presence_threshold" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["csi_presence_threshold"], ("value",))
            if val is not None:
                self._csi_presence_threshold = max(0.01, min(5.0, val))
        if "csi_breathing_threshold" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["csi_breathing_threshold"], ("value",))
            if val is not None:
                self._csi_breathing_threshold = max(0.01, min(5.0, val))
                self._tracker.breathing_threshold = self._csi_breathing_threshold
        if "ftm_delta_threshold_m" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["ftm_delta_threshold_m"], ("value",))
            if val is not None:
                self._ftm_delta_threshold_m = max(0.05, min(3.0, val))
        if "lqi_delta_threshold" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["lqi_delta_threshold"], ("value",))
            if val is not None:
                self._lqi_delta_threshold = max(1.0, min(60.0, val))
        if "plug_power_threshold_w" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["plug_power_threshold_w"], ("value",))
            if val is not None:
                self._plug_power_threshold_w = max(1.0, min(500.0, val))
                for p_entry in self._plug_states.values():
                    p_entry["threshold_w"] = self._plug_power_threshold_w
        if "inactivity_timeout_seconds" in raw_thresholds:
            val = _extract_numeric(
                raw_thresholds["inactivity_timeout_seconds"], ("value",)
            )
            if val is not None:
                self._tracker.inactivity_timeout_s = max(0.0, min(120.0, val))
        if "csi_ttl_seconds" in raw_thresholds:
            val = _extract_numeric(raw_thresholds["csi_ttl_seconds"], ("value",))
            if val is not None:
                self._csi_ttl_seconds = max(1.0, min(120.0, val))

    def _purge_sensor(self, sensor_id: str) -> None:
        sid = str(sensor_id or "").strip()
        if not sid:
            return
        self._csi_node_samples.pop(sid, None)
        self._csi_node_timestamps.pop(sid, None)
        low_sid = sid.lower()
        stale_pairs = [
            pair
            for pair in self._csi_links
            if pair[0].lower() == low_sid or pair[1].lower() == low_sid
        ]
        for pair in stale_pairs:
            self._csi_links.pop(pair, None)
            self._csi_link_timestamps.pop(pair, None)
        # Immediately clear any track attributed to the unavailable sensor.
        tracks = getattr(self._tracker, "_tracks", None)
        if isinstance(tracks, dict):
            to_drop = [
                tid
                for tid, tr in tracks.items()
                if (low_sid in str(getattr(tr, "primary_sensor", "") or "").lower())
                or any(
                    low_sid
                    in str(
                        (d.get("sensor") or d.get("sensor_id") or d.get("id") or d)
                        if isinstance(d, Mapping)
                        else d
                    ).lower()
                    for d in (getattr(tr, "detected_by", None) or ())
                )
            ]
            for tid in to_drop:
                tracks.pop(tid, None)

    def _expire_stale_csi(self, now_ts: float) -> None:
        ttl = self._csi_ttl_seconds
        expired_nodes = [
            sid
            for sid, ts_val in self._csi_node_timestamps.items()
            if (now_ts - ts_val) > ttl
        ]
        for sid in expired_nodes:
            self._csi_node_samples.pop(sid, None)
            self._csi_node_timestamps.pop(sid, None)
        expired_links = [
            pair
            for pair, ts_val in self._csi_link_timestamps.items()
            if (now_ts - ts_val) > ttl
        ]
        for pair in expired_links:
            self._csi_links.pop(pair, None)
            self._csi_link_timestamps.pop(pair, None)
        if (
            self._radio_links
            and self._radio_links_timestamp is not None
            and (now_ts - self._radio_links_timestamp) > ttl
        ):
            self._radio_links = []
            self._radio_links_timestamp = None

    def _update_csi(self, raw_csi: Any, timestamp: float) -> None:
        if isinstance(raw_csi, Mapping):
            for raw_key, raw_val in raw_csi.items():
                pair = _parse_pair_key(raw_key)
                val = _extract_numeric(
                    raw_val, ("variance", "csi_variance", "intensity", "value")
                )
                if val is None:
                    continue
                if pair is not None:
                    if val <= 0.0:
                        self._csi_links.pop(pair, None)
                        self._csi_link_timestamps.pop(pair, None)
                    else:
                        self._csi_links[pair] = val
                        self._csi_link_timestamps[pair] = timestamp
                else:
                    key_str = str(raw_key).strip()
                    if key_str and not _is_excluded_system_node(key_str):
                        if val <= 0.0:
                            self._csi_node_samples.pop(key_str, None)
                            self._csi_node_timestamps.pop(key_str, None)
                        else:
                            self._csi_node_samples[key_str] = val
                            self._csi_node_timestamps[key_str] = timestamp
        elif isinstance(raw_csi, Sequence) and not isinstance(raw_csi, (str, bytes)):
            links: list[Any] = []
            for item in raw_csi:
                if not isinstance(item, Mapping):
                    continue
                pair = _parse_pair_key(item.get("pair") or item.get("nodes"))
                if pair is not None and ("from" not in item and "start" not in item):
                    val = _extract_numeric(
                        item, ("variance", "csi_variance", "intensity", "value")
                    )
                    if val is not None:
                        if val <= 0.0:
                            self._csi_links.pop(pair, None)
                            self._csi_link_timestamps.pop(pair, None)
                        else:
                            self._csi_links[pair] = val
                            self._csi_link_timestamps[pair] = timestamp
                else:
                    links.append(dict(item))
            if links:
                self._radio_links = links
                self._radio_links_timestamp = timestamp

    def _build_live_radio_links(
        self, node_positions: Mapping[str, tuple[float, float]]
    ) -> list[Any]:
        links: list[Any] = list(self._radio_links)
        if not self._csi_node_samples:
            return links

        for sensor_id, raw_val in sorted(self._csi_node_samples.items()):
            if raw_val < self._csi_presence_threshold:
                continue
            intensity = min(5.0, max(0.05, raw_val * 4.0))
            matched_node = None
            if sensor_id in node_positions:
                matched_node = sensor_id
            else:
                low_sensor = sensor_id.lower()
                for nid in sorted(node_positions):
                    if nid.lower() in low_sensor:
                        matched_node = nid
                        break

            if matched_node is not None and len(node_positions) >= 2:
                p0 = node_positions[matched_node]
                other_id = min(
                    (nid for nid in node_positions if nid != matched_node),
                    key=lambda nid: math.hypot(
                        node_positions[nid][0] - p0[0],
                        node_positions[nid][1] - p0[1],
                    ),
                )
                links.append(
                    RadioLink(
                        link_id=f"csi_node:{sensor_id}",
                        start=p0,
                        end=node_positions[other_id],
                        intensity=intensity,
                        kind="csi",
                        nodes=(matched_node, other_id),
                    )
                )
            else:
                active_rooms = self._last_map_snapshot.get("rooms") or self._rooms
                if active_rooms:
                    low_sensor = sensor_id.lower()
                    target_room = next(
                        (
                            r
                            for r in active_rooms
                            if str(r.get("area_id", "")).lower() in low_sensor
                            or str(r.get("name", "")).lower() in low_sensor
                        ),
                        active_rooms[0],
                    )
                    centroid = _room_centroid(target_room)
                    if centroid is not None:
                        cx, cy = centroid
                        links.append(
                            RadioLink(
                                link_id=f"csi_room:{sensor_id}",
                                start=(max(0.1, cx - 0.4), max(0.1, cy - 0.4)),
                                end=(cx + 0.4, cy + 0.4),
                                intensity=intensity,
                                kind="csi",
                                floor_id=target_room.get("floor_id"),
                                nodes=(sensor_id,),
                            )
                        )
        return links

    def _recompute_topology_snapshot(self) -> None:
        rooms_built = generate_initial_room_layouts(
            self._rooms,
            room_layouts=self._room_layouts or None,
        )
        room_floor_by_area = {
            str(r["area_id"]): (str(r["floor_id"]).strip() if r.get("floor_id") else None)
            for r in rooms_built
            if r.get("area_id")
        }

        multifloor_active = bool(
            self._floors
            or self._stairs
            or self._ha_node_floors
            or self._node_floor_overrides
            or any("floor_id" in r for r in rooms_built)
        )
        elev_by_floor = _floor_elevation_map(self._floors)

        all_node_ids_set: set[str] = set()
        for a, b in self._ftm_distances:
            all_node_ids_set.add(a)
            all_node_ids_set.add(b)
        for a, b in self._lqi_matrix:
            all_node_ids_set.add(a)
            all_node_ids_set.add(b)
        if self._ha_nodes_received:
            all_node_ids_set.update(nid for nid in self._ha_node_ids if nid)
        else:
            all_node_ids_set.update(nid for nid in self._ha_node_floors if nid)
            all_node_ids_set.update(nid for nid in self._ha_node_areas if nid)
            all_node_ids_set.update(nid for nid in self._node_floor_overrides if nid)
            all_node_ids_set.update(nid for nid in self._saved_node_positions if nid)
            for existing in self._last_map_snapshot.get("nodes", []):
                if isinstance(existing, Mapping) and existing.get("id"):
                    all_node_ids_set.add(str(existing["id"]).strip())
        all_node_ids = sorted(
            nid for nid in all_node_ids_set if nid and not _is_excluded_system_node(nid)
        )

        effective_ha_floors: dict[str, str | None] = {}
        for nid in all_node_ids:
            if nid in self._ha_node_floors and self._ha_node_floors[nid] is not None:
                effective_ha_floors[nid] = self._ha_node_floors[nid]
            else:
                area_id = self._ha_node_areas.get(nid)
                if area_id and room_floor_by_area.get(area_id):
                    effective_ha_floors[nid] = room_floor_by_area[area_id]
                elif nid in self._ha_node_floors:
                    effective_ha_floors[nid] = self._ha_node_floors[nid]

        resolved_floors = (
            resolve_node_floors(
                all_node_ids,
                ha_node_floors=effective_ha_floors,
                node_floor_overrides=self._node_floor_overrides,
            )
            if multifloor_active
            else {}
        )

        radio_linked_nodes: set[str] = set()
        for a, b in self._ftm_distances:
            radio_linked_nodes.add(a)
            radio_linked_nodes.add(b)
        for a, b in self._lqi_matrix:
            radio_linked_nodes.add(a)
            radio_linked_nodes.add(b)

        radio_positions: dict[str, tuple[float, float]] = {}
        if self._ftm_distances or self._lqi_matrix:
            radio_positions = solve_node_positions(
                ftm_distances=self._ftm_distances or None,
                lqi_matrix=self._lqi_matrix or None,
                node_ids=all_node_ids or None,
                previous_positions=self._previous_positions or None,
                floors=self._floors if multifloor_active else None,
                node_floors=effective_ha_floors if multifloor_active else None,
                node_floor_overrides=(
                    self._node_floor_overrides if multifloor_active else None
                ),
            )

        has_room_attached_node = any(
            (self._ha_node_areas.get(nid) or "") in room_floor_by_area
            for nid in all_node_ids
        )
        pure_radio_only = (
            bool(self._ftm_distances or self._lqi_matrix)
            and not self._saved_node_positions
            and not has_room_attached_node
            and not rooms_built
            and all(nid in radio_linked_nodes for nid in all_node_ids)
        )

        if pure_radio_only:
            positions = radio_positions
        else:
            positions = place_nodes_with_rooms_and_overrides(
                all_node_ids,
                rooms=rooms_built,
                node_areas=self._ha_node_areas,
                resolved_node_floors=resolved_floors if multifloor_active else None,
                saved_node_positions=self._saved_node_positions or None,
                radio_positions=radio_positions or None,
                radio_linked_nodes=radio_linked_nodes,
            )

        self._previous_positions = dict(positions)

        if self._wall_overrides is not None:
            walls_list = [
                _enrich_wall_3d(w, elev_by_floor) if multifloor_active else dict(w)
                for w in self._wall_overrides
            ]
        else:
            walls_objs = infer_walls(
                positions,
                lqi_matrix=self._lqi_matrix or None,
                resolved_node_floors=resolved_floors if multifloor_active else None,
                floor_elevations=elev_by_floor if multifloor_active else None,
                include_3d_fields=multifloor_active,
            )
            walls_list = [w.to_dict() for w in walls_objs]

        bounds = compute_plan_bounds(rooms_built, positions)
        if pure_radio_only and positions:
            xs = [pos[0] for pos in positions.values()]
            ys = [pos[1] for pos in positions.values()]
            bounds = {
                "width_m": round(max(xs) - min(xs), 3),
                "height_m": round(max(ys) - min(ys), 3),
            }

        node_entries: list[dict[str, Any]] = []
        unassigned_nodes: list[str] = []
        for nid in sorted(positions.keys()):
            px, py = positions[nid]
            entry: dict[str, Any] = {
                "id": nid,
                "x": round(px, 3),
                "y": round(py, 3),
            }
            meta = self._ha_node_meta.get(nid)
            if meta:
                for mkey in ("name", "kind", "entity_id"):
                    if meta.get(mkey):
                        entry[mkey] = meta[mkey]
            area_id = self._ha_node_areas.get(nid)
            if area_id:
                entry["area_id"] = area_id
            if multifloor_active:
                fid = resolved_floors.get(nid)
                entry["floor_id"] = fid
                entry["z"] = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
                if nid in effective_ha_floors:
                    entry["ha_floor_id"] = effective_ha_floors[nid]
                if not fid:
                    unassigned_nodes.append(nid)
            node_entries.append(entry)

        map_snap: dict[str, Any] = {
            "bounds": bounds,
            "nodes": node_entries,
            "inferred_walls": walls_list,
        }
        if multifloor_active:
            map_snap["floors"] = normalize_floors(self._floors)
            map_snap["stairs"] = [dict(s) for s in self._stairs]
            map_snap["node_floor_overrides"] = dict(self._node_floor_overrides)
            map_snap["unassigned_nodes"] = sorted(unassigned_nodes)

        if rooms_built:
            map_snap["rooms"] = (
                [_enrich_room_3d(r, elev_by_floor) for r in rooms_built]
                if multifloor_active
                else [dict(r) for r in rooms_built]
            )
        else:
            map_snap["rooms"] = []

        if self._room_layouts:
            map_snap["room_layouts"] = {k: dict(v) for k, v in self._room_layouts.items()}
        if self._saved_node_positions:
            map_snap["node_positions"] = {
                k: dict(v) for k, v in self._saved_node_positions.items()
            }

        self._last_map_snapshot = map_snap

    def set_layout_overrides(self, overrides: Mapping[str, Any]) -> dict[str, Any]:
        """Apply persisted floor/stair/room_layouts/node_positions overrides and recompute."""
        if isinstance(overrides, Mapping):
            if isinstance(overrides.get("floors"), list) and overrides["floors"]:
                self._floors = normalize_floors(overrides["floors"])
            if isinstance(overrides.get("stairs"), list):
                self._stairs = [
                    dict(s) for s in overrides["stairs"] if isinstance(s, Mapping)
                ]
            if isinstance(overrides.get("node_floor_overrides"), Mapping):
                self._node_floor_overrides = {
                    str(k).strip(): str(v).strip()
                    for k, v in overrides["node_floor_overrides"].items()
                    if str(k).strip()
                    and not _is_excluded_system_node(k)
                    and v is not None
                    and str(v).strip()
                }
            if isinstance(overrides.get("room_layouts"), Mapping):
                for raw_aid, raw_layout in overrides["room_layouts"].items():
                    aid = str(raw_aid or "").strip()
                    if aid and isinstance(raw_layout, Mapping):
                        self._room_layouts[aid] = dict(raw_layout)
            if isinstance(overrides.get("node_positions"), Mapping):
                for raw_nid, raw_pos in overrides["node_positions"].items():
                    nid = str(raw_nid or "").strip()
                    if not nid or _is_excluded_system_node(nid) or not isinstance(raw_pos, Mapping):
                        continue
                    try:
                        nx = round(float(raw_pos["x"]), 3)
                        ny = round(float(raw_pos["y"]), 3)
                    except (KeyError, TypeError, ValueError):
                        continue
                    if math.isfinite(nx) and math.isfinite(ny):
                        self._saved_node_positions[nid] = {"x": nx, "y": ny}
            if isinstance(overrides.get("inferred_walls"), list):
                self._wall_overrides = [
                    dict(w) for w in overrides["inferred_walls"] if isinstance(w, Mapping)
                ]
        self._recompute_topology_snapshot()
        return self.step()

    def ingest(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Ingest real FTM/LQI/CSI/door/plug/floor/room data and return updated snapshot."""
        ts = _extract_numeric(payload.get("timestamp"), ("timestamp",))
        resolved_ts = float(time.time() if ts is None else ts)

        topology_dirty = False
        if "ftm_distances" in payload:
            self._ftm_distances.update(
                _parse_pair_float_map(
                    payload["ftm_distances"], ("distance_m", "distance", "value")
                )
            )
            topology_dirty = True

        if "lqi_matrix" in payload and not self._csi_ftm_only:
            parsed_lqi = _parse_pair_float_map(payload["lqi_matrix"], ("lqi", "value"))
            self._lqi_matrix.update(
                {
                    pair: val
                    for pair, val in parsed_lqi.items()
                    if not _is_excluded_system_node(pair[0])
                    and not _is_excluded_system_node(pair[1])
                }
            )
            topology_dirty = True

        if "floors" in payload and isinstance(payload["floors"], Sequence) and not isinstance(
            payload["floors"], (str, bytes)
        ):
            self._floors = normalize_floors(
                [f for f in payload["floors"] if isinstance(f, Mapping)]
            )
            topology_dirty = True

        if "stairs" in payload and isinstance(payload["stairs"], Sequence) and not isinstance(
            payload["stairs"], (str, bytes)
        ):
            self._stairs = [
                dict(s) for s in payload["stairs"] if isinstance(s, Mapping)
            ]
            topology_dirty = True

        if "rooms" in payload and isinstance(payload["rooms"], Sequence) and not isinstance(
            payload["rooms"], (str, bytes)
        ):
            self._rooms = [
                dict(r) for r in payload["rooms"] if isinstance(r, Mapping)
            ]
            topology_dirty = True

        if "nodes" in payload and isinstance(payload["nodes"], Sequence) and not isinstance(
            payload["nodes"], (str, bytes)
        ):
            room_floor_by_area = {
                str(r["area_id"]): (str(r["floor_id"]).strip() if r.get("floor_id") else None)
                for r in self._rooms
                if r.get("area_id")
            }
            incoming_ids: set[str] = set()
            for raw_node in payload["nodes"]:
                if not isinstance(raw_node, Mapping):
                    continue
                nid = str(raw_node.get("id") or raw_node.get("entity_id") or "").strip()
                if not nid or _is_excluded_system_node(nid) or _is_excluded_system_node(raw_node.get("entity_id")) or _is_excluded_system_node(raw_node.get("name")):
                    continue
                if self._csi_ftm_only and str(raw_node.get("kind") or "").lower() == "plug":
                    continue
                incoming_ids.add(nid)
                raw_area = raw_node.get("area_id")
                area_id = str(raw_area).strip() if raw_area else None
                self._ha_node_areas[nid] = area_id
                meta: dict[str, Any] = {}
                for mkey in ("name", "kind", "entity_id"):
                    if raw_node.get(mkey):
                        meta[mkey] = str(raw_node[mkey]).strip()
                if meta:
                    self._ha_node_meta[nid] = meta
                raw_fid = raw_node.get("floor_id")
                fid = str(raw_fid).strip() if raw_fid else None
                if fid is None and area_id:
                    fid = room_floor_by_area.get(area_id)
                self._ha_node_floors[nid] = fid
            self._ha_nodes_received = True
            removed_ids = (
                set(self._ha_node_meta.keys())
                | set(self._ha_node_areas.keys())
                | set(self._ha_node_floors.keys())
                | self._ha_node_ids
            ) - incoming_ids
            self._ha_node_ids = incoming_ids
            if removed_ids:
                for rid in removed_ids:
                    self._ha_node_areas.pop(rid, None)
                    self._ha_node_floors.pop(rid, None)
                    self._ha_node_meta.pop(rid, None)
                    self._csi_node_samples.pop(rid, None)
                self._tracker.reset()
            topology_dirty = True

        if "detection_thresholds" in payload and isinstance(
            payload["detection_thresholds"], Mapping
        ):
            prev_only = self._csi_ftm_only
            self._apply_detection_thresholds(payload["detection_thresholds"])
            if self._csi_ftm_only != prev_only:
                topology_dirty = True

        if "unavailable_sensors" in payload and isinstance(
            payload["unavailable_sensors"], Sequence
        ) and not isinstance(payload["unavailable_sensors"], (str, bytes)):
            for raw_sid in payload["unavailable_sensors"]:
                self._purge_sensor(str(raw_sid or ""))

        if "csi_samples" in payload:
            self._update_csi(payload["csi_samples"], resolved_ts)

        if "entry_door_sensors" in payload and isinstance(
            payload["entry_door_sensors"], Sequence
        ) and not isinstance(payload["entry_door_sensors"], (str, bytes)):
            self._entry_door_sensors = [
                str(e).strip()
                for e in payload["entry_door_sensors"]
                if str(e or "").strip()
            ]

        if "known_people" in payload and isinstance(
            payload["known_people"], Sequence
        ) and not isinstance(payload["known_people"], (str, bytes)):
            self._identity_manager.update_people(payload["known_people"], resolved_ts)

        if topology_dirty:
            self._recompute_topology_snapshot()
            topology_dirty = False

        if "door_events" in payload:
            self._update_doors(payload["door_events"], resolved_ts)
            room_centroids: dict[str, tuple[float, float]] = {}
            for room in self._last_map_snapshot.get("rooms", []):
                if isinstance(room, Mapping) and room.get("area_id"):
                    cent = _room_centroid(room)
                    if cent is not None:
                        room_centroids[str(room["area_id"])] = cent
            entry_set = {e.lower() for e in self._entry_door_sensors}
            enriched_door_events: list[dict[str, Any]] = []
            for d in self._door_events.values():
                d_copy = dict(d)
                did = str(d_copy.get("door_id") or "")
                if "is_entry_door" not in d_copy and entry_set:
                    d_copy["is_entry_door"] = did.lower() in entry_set
                enriched_door_events.append(d_copy)
            self._identity_manager.record_door_events(
                enriched_door_events,
                resolved_ts,
                room_centroids=room_centroids,
            )

        if "plug_states" in payload and not self._csi_ftm_only:
            self._update_plugs(payload["plug_states"])

        self._has_data = True
        return self.step(timestamp=resolved_ts)

    def step(self, timestamp: float | None = None) -> dict[str, Any]:
        """Advance live tracking using the latest ingested map and sensor state."""
        resolved_ts = float(time.time() if timestamp is None else timestamp)
        self._expire_stale_csi(resolved_ts)
        map_snap = self._last_map_snapshot
        node_positions = {
            str(n["id"]): (float(n["x"]), float(n["y"]))
            for n in map_snap.get("nodes", [])
            if isinstance(n, Mapping) and "id" in n
        }

        adjusted_csi: dict[tuple[str, str], float] | None = None
        if self._csi_links:
            flat_csi = {f"{a}|{b}": val for (a, b), val in self._csi_links.items()}
            adjusted_flat = self._calibration.apply_csi_baseline(flat_csi)
            adjusted_csi = {}
            for key, val in adjusted_flat.items():
                pair = _parse_pair_key(key)
                if pair is not None:
                    adjusted_csi[pair] = val

        radio_links = self._build_live_radio_links(node_positions)
        all_away = self._identity_manager.all_residents_away()
        snapshot = step_tracking(
            self._tracker,
            map_snapshot=map_snap,
            rooms=map_snap.get("rooms", []),
            node_positions=map_snap.get("nodes", []),
            radio_links=radio_links or None,
            csi_links=adjusted_csi,
            door_events=list(self._door_events.values()) or None,
            power_plugs=(None if self._csi_ftm_only else (list(self._plug_states.values()) or None)),
            floors=map_snap.get("floors"),
            stairs=map_snap.get("stairs"),
            node_floor_overrides=map_snap.get("node_floor_overrides"),
            unassigned_nodes=map_snap.get("unassigned_nodes"),
            all_residents_away=all_away,
            timestamp=resolved_ts,
        )
        if map_snap.get("nodes"):
            snapshot["nodes"] = [dict(n) for n in map_snap["nodes"]]

        enriched_targets, house_status = self._identity_manager.apply(
            snapshot.get("targets", []), resolved_ts
        )
        snapshot["targets"] = enriched_targets
        snapshot["known_people"] = self._identity_manager.known_people
        snapshot["entry_door_sensors"] = list(self._entry_door_sensors)
        snapshot["house_occupancy_status"] = house_status
        snapshot["detection_thresholds"] = {
            "csi_ftm_only": self._csi_ftm_only,
            "csi_presence_threshold": round(self._csi_presence_threshold, 4),
            "csi_breathing_threshold": round(self._csi_breathing_threshold, 4),
            "ftm_delta_threshold_m": round(self._ftm_delta_threshold_m, 4),
            "lqi_delta_threshold": round(self._lqi_delta_threshold, 4),
            "plug_power_threshold_w": round(self._plug_power_threshold_w, 4),
            "inactivity_timeout_seconds": round(float(self._tracker.inactivity_timeout_s), 3),
        }
        return snapshot


async def run_engine(
    *,
    options_path: Path = OPTIONS_PATH,
    layout_path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> None:
    """Run the EchoMap engine HTTP server and demo or live tracking loop."""
    options = load_options(options_path)
    configure_logging(str(options.get("log_level", "info")))
    mode = str(options.get("mode", "demo"))
    poll_interval = int(options.get("lqi_poll_interval_seconds", 900))
    update_hz = float(options.get("update_hz", 2.0))
    particle_count = int(options.get("particle_count", 200))
    port = int(options.get("port", 8765))

    calibration_manager = CalibrationManager()
    live_pipeline = LiveIngestionPipeline(
        particle_count=particle_count,
        calibration_manager=calibration_manager,
    )
    simulator = (
        DemoScenarioSimulator(tick_hz=update_hz, particle_count=particle_count)
        if mode == "demo"
        else None
    )

    server_ref: dict[str, EchoMapEngineServer] = {}

    def _handle_layout_saved(saved_overrides: dict[str, Any]) -> None:
        srv = server_ref.get("server")
        if simulator is not None:
            simulator.set_layout_overrides(saved_overrides)
            if srv is not None:
                srv.update_snapshot(simulator.next_snapshot())
            return
        snap = live_pipeline.set_layout_overrides(saved_overrides)
        if srv is not None and (
            live_pipeline.has_data
            or bool(saved_overrides.get("room_layouts"))
            or bool(saved_overrides.get("node_positions"))
        ):
            srv.update_snapshot(snap)

    def _handle_ingest(payload: Mapping[str, Any]) -> dict[str, Any]:
        snapshot = live_pipeline.ingest(payload)
        srv = server_ref.get("server")
        if mode == "live" and srv is not None:
            srv.update_snapshot(snapshot)
        return {
            "status": "ingested",
            "mode": mode,
            "accepted_keys": sorted(str(k) for k in payload.keys()),
            "target_count": len(snapshot.get("targets", [])),
            "timestamp": snapshot.get("timestamp", round(time.time(), 3)),
        }

    initial_overrides = load_layout_overrides(layout_path)
    if initial_overrides:
        if simulator is not None:
            simulator.set_layout_overrides(initial_overrides)
        live_pipeline.set_layout_overrides(initial_overrides)

    server = EchoMapEngineServer(
        host="0.0.0.0",
        port=port,
        layout_path=layout_path,
        on_layout_saved=_handle_layout_saved,
        on_calibrate=lambda payload: calibration_manager.calibrate(
            reason=str(payload.get("reason", "manual"))
        ),
        on_ingest=_handle_ingest,
    )
    server_ref["server"] = server
    if simulator is not None:
        server.update_snapshot(simulator.next_snapshot())

    await server.start()
    _LOGGER.info(
        "EchoMap Engine started on port %s (mode=%s, update_hz=%.2f, particle_count=%s, lqi_poll_interval_seconds=%s).",
        server.bound_port,
        mode,
        update_hz,
        particle_count,
        poll_interval,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            # Windows event loops do not support add_signal_handler.
            pass

    tick_interval = 1.0 / update_hz
    try:
        while not stop_event.is_set():
            if simulator is not None:
                server.update_snapshot(simulator.next_snapshot())
            elif live_pipeline.has_data:
                server.update_snapshot(live_pipeline.step())
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=tick_interval)
            except asyncio.TimeoutError:
                continue
    finally:
        await server.stop()
        _LOGGER.info("EchoMap Engine stopped cleanly.")


def main() -> None:
    """CLI entrypoint."""
    try:
        asyncio.run(run_engine())
    except KeyboardInterrupt:
        _LOGGER.info("EchoMap Engine interrupted.")


if __name__ == "__main__":
    main()
