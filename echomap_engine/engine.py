"""EchoMap Engine entrypoint (Phase 1–4 server, demo simulator & tracking)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import signal
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    from .calibration import CalibrationManager
    from .map_solver import RadioPropagationModel, build_spatial_map
    from .particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from .server import DEFAULT_LAYOUT_OVERRIDES_PATH, EchoMapEngineServer
    from .walkthrough import WalkthroughSession
except ImportError:
    from calibration import CalibrationManager
    from map_solver import RadioPropagationModel, build_spatial_map
    from particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from server import DEFAULT_LAYOUT_OVERRIDES_PATH, EchoMapEngineServer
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


def compute_map_snapshot(
    ftm_distances: Mapping[tuple[str, str], float] | None = None,
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    model: RadioPropagationModel | None = None,
    walkthrough: WalkthroughSession | None = None,
    previous_positions: Mapping[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Compute a 2D spatial map dictionary from FTM distances, LQI, and rooms."""
    snapshot = build_spatial_map(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        model=model,
        previous_positions=previous_positions,
    ).to_dict()
    if walkthrough is not None:
        snapshot["rooms"] = walkthrough.to_room_dicts()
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
        timestamp=resolved_ts,
    )

    return {
        "timestamp": resolved_ts,
        "bounds": normalized_bounds,
        "rooms": normalized_rooms,
        "inferred_walls": normalized_walls,
        "targets": targets,
    }


class DemoScenarioSimulator:
    """Simulated 2-room, 1-wall, 1-2 target scenario for out-of-the-box demo mode."""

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
        self._rooms: list[dict[str, Any]] = [
            {
                "area_id": "salon",
                "name": "Salon",
                "polygon": [[0.0, 0.0], [6.2, 0.0], [6.2, 4.8], [0.0, 4.8], [0.0, 0.0]],
            },
            {
                "area_id": "cuisine",
                "name": "Cuisine",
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
            }
        ]
        self._nodes: dict[str, tuple[float, float]] = {
            "esp_salon_1": (0.8, 0.8),
            "esp_salon_2": (5.4, 4.0),
            "esp_cuisine_1": (6.9, 0.8),
            "esp_cuisine_2": (10.7, 4.0),
        }
        self._tracker = ParticleTracker(
            num_particles=self.particle_count,
            csi_only_spawn_confirm_steps=1,
            seed=seed,
        )
        self._step_idx = 0

    def next_snapshot(self, timestamp: float | None = None) -> dict[str, Any]:
        """Advance the demo simulation by one tick and return the tracking snapshot."""
        dt = 1.0 / self.tick_hz
        ts = float(time.time() if timestamp is None else timestamp)
        phase = self._step_idx * dt * 0.75
        self._step_idx += 1

        x1 = 3.1 + 1.6 * math.sin(phase)
        y1 = 2.4 + 1.1 * math.cos(phase * 0.8)
        links: list[RadioLink] = [
            RadioLink(
                link_id="demo_salon",
                start=(max(0.4, x1 - 0.6), max(0.4, y1 - 0.8)),
                end=(min(5.8, x1 + 0.6), min(4.4, y1 + 0.8)),
                intensity=2.4,
                kind="csi",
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
                )
            )

        return step_tracking(
            self._tracker,
            bounds=self._bounds,
            rooms=self._rooms,
            inferred_walls=self._walls,
            node_positions=self._nodes,
            radio_links=links,
            timestamp=ts,
        )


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


class LiveIngestionPipeline:
    """Stateful real-time ingestion pipeline for `mode == 'live'`."""

    def __init__(
        self,
        *,
        particle_count: int = 200,
        calibration_manager: CalibrationManager | None = None,
        seed: int = 42,
    ) -> None:
        self.particle_count = _clamp_int(particle_count, 50, 1000, 200)
        self._calibration = calibration_manager or CalibrationManager()
        self._tracker = ParticleTracker(
            num_particles=self.particle_count,
            csi_only_spawn_confirm_steps=1,
            seed=seed,
        )
        self._ftm_distances: dict[tuple[str, str], float] = {}
        self._lqi_matrix: dict[tuple[str, str], float] = {}
        self._csi_links: dict[tuple[str, str], float] = {}
        self._csi_node_samples: dict[str, float] = {}
        self._radio_links: list[Any] = []
        self._door_events: dict[str, dict[str, Any]] = {}
        self._plug_states: dict[str, dict[str, Any]] = {}
        self._rooms: list[dict[str, Any]] = []
        self._previous_positions: dict[str, tuple[float, float]] = {}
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
                    entry["power_w"] = float(entry.get("threshold_w") or 20.0)
                elif state_str in {"off", "false", "0"}:
                    entry["power_w"] = 0.0
            self._plug_states[entity_id] = entry

    def _update_csi(self, raw_csi: Any) -> None:
        if isinstance(raw_csi, Mapping):
            for raw_key, raw_val in raw_csi.items():
                pair = _parse_pair_key(raw_key)
                val = _extract_numeric(
                    raw_val, ("variance", "csi_variance", "intensity", "value")
                )
                if val is None:
                    continue
                if pair is not None:
                    self._csi_links[pair] = val
                else:
                    key_str = str(raw_key).strip()
                    if key_str:
                        self._csi_node_samples[key_str] = val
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
                        self._csi_links[pair] = val
                else:
                    links.append(dict(item))
            if links:
                self._radio_links = links

    def _build_live_radio_links(
        self, node_positions: Mapping[str, tuple[float, float]]
    ) -> list[Any]:
        links: list[Any] = list(self._radio_links)
        if not self._csi_node_samples:
            return links

        for sensor_id, raw_val in sorted(self._csi_node_samples.items()):
            if raw_val < 0.05:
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
                    )
                )
            elif self._rooms:
                low_sensor = sensor_id.lower()
                target_room = next(
                    (
                        r
                        for r in self._rooms
                        if str(r.get("area_id", "")).lower() in low_sensor
                        or str(r.get("name", "")).lower() in low_sensor
                    ),
                    self._rooms[0],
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
                        )
                    )
        return links

    def ingest(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Ingest real FTM/LQI/CSI/door/plug/room data and return updated snapshot."""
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

        if "lqi_matrix" in payload:
            self._lqi_matrix.update(
                _parse_pair_float_map(payload["lqi_matrix"], ("lqi", "value"))
            )
            topology_dirty = True

        if "rooms" in payload and isinstance(payload["rooms"], Sequence) and not isinstance(
            payload["rooms"], (str, bytes)
        ):
            self._rooms = [
                dict(r) for r in payload["rooms"] if isinstance(r, Mapping)
            ]
            topology_dirty = True

        if "csi_samples" in payload:
            self._update_csi(payload["csi_samples"])

        if "door_events" in payload:
            self._update_doors(payload["door_events"], resolved_ts)

        if "plug_states" in payload:
            self._update_plugs(payload["plug_states"])

        if topology_dirty:
            if self._ftm_distances or self._lqi_matrix:
                map_snap = compute_map_snapshot(
                    ftm_distances=self._ftm_distances or None,
                    lqi_matrix=self._lqi_matrix or None,
                    previous_positions=self._previous_positions or None,
                )
                self._previous_positions = {
                    str(n["id"]): (float(n["x"]), float(n["y"]))
                    for n in map_snap.get("nodes", [])
                    if isinstance(n, Mapping) and "id" in n
                }
            else:
                map_snap = {
                    "bounds": _rooms_bounds(self._rooms),
                    "nodes": list(self._last_map_snapshot.get("nodes", [])),
                    "inferred_walls": list(
                        self._last_map_snapshot.get("inferred_walls", [])
                    ),
                }
            if self._rooms:
                map_snap["rooms"] = [dict(r) for r in self._rooms]
                if (
                    float(map_snap.get("bounds", {}).get("width_m", 0.0)) <= 0.0
                    and float(map_snap.get("bounds", {}).get("height_m", 0.0)) <= 0.0
                ):
                    map_snap["bounds"] = _rooms_bounds(self._rooms)
            else:
                map_snap.setdefault("rooms", [])
            self._last_map_snapshot = map_snap

        self._has_data = True
        return self.step(timestamp=resolved_ts)

    def step(self, timestamp: float | None = None) -> dict[str, Any]:
        """Advance live tracking using the latest ingested map and sensor state."""
        resolved_ts = float(time.time() if timestamp is None else timestamp)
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
        snapshot = step_tracking(
            self._tracker,
            map_snapshot=map_snap,
            rooms=map_snap.get("rooms", []),
            node_positions=map_snap.get("nodes", []),
            radio_links=radio_links or None,
            csi_links=adjusted_csi,
            door_events=list(self._door_events.values()) or None,
            power_plugs=list(self._plug_states.values()) or None,
            timestamp=resolved_ts,
        )
        if map_snap.get("nodes"):
            snapshot["nodes"] = [dict(n) for n in map_snap["nodes"]]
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

    server = EchoMapEngineServer(
        host="0.0.0.0",
        port=port,
        layout_path=layout_path,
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
