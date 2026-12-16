"""Ephemeral real-time hub bridging the EchoMap engine to Home Assistant."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from pathlib import Path
import time
from typing import Any, Awaitable, Callable, Iterable, Mapping
from urllib import error as urllib_error, request as urllib_request

from .const import (
    DEFAULT_AUTO_CALIBRATION_COOLDOWN_SECONDS,
    DEFAULT_DISCOVERY_DEBOUNCE_SECONDS,
    DEFAULT_ENGINE_URL,
    DEFAULT_LQI_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL_SECONDS,
    EVENT_ZONE_CROSSED,
)
from .discovery import (
    async_discover_ha_context,
    deduplicate_nodes_with_zigbee,
    discover_known_people,
    merge_discovery_with_options,
)
from .zigbee_topology import resolve_lqi_matrix_by_device_name

_LOGGER = logging.getLogger(__name__)
_LAYOUT_KEYS = (
    "inferred_walls",
    "nodes",
    "rooms",
    "bounds",
    "node_floor_overrides",
    "floors",
    "stairs",
    "room_layouts",
    "node_positions",
)


def _sanitize_floors_list(raw_floors: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    if not isinstance(raw_floors, list):
        return cleaned
    for item in raw_floors:
        if not isinstance(item, Mapping):
            continue
        floor_id = str(item.get("floor_id") or item.get("id") or "").strip()
        if not floor_id:
            continue
        name = str(item.get("name") or floor_id).strip() or floor_id
        try:
            level = int(item.get("level", 0))
        except (TypeError, ValueError):
            level = 0
        elev_val: float | None = None
        if "elevation_m" in item and item["elevation_m"] is not None:
            try:
                parsed = float(item["elevation_m"])
                if math.isfinite(parsed):
                    elev_val = parsed
            except (TypeError, ValueError):
                elev_val = None
        if elev_val is None:
            elev_val = float(level) * 2.7
        cleaned.append(
            {
                "floor_id": floor_id,
                "name": name,
                "level": level,
                "elevation_m": round(elev_val, 3),
            }
        )
    return cleaned


def _sanitize_stairs_list(raw_stairs: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    if not isinstance(raw_stairs, list):
        return cleaned
    for idx, item in enumerate(raw_stairs):
        if not isinstance(item, Mapping):
            continue
        from_floor = str(item.get("from_floor") or "").strip()
        to_floor = str(item.get("to_floor") or "").strip()
        if not from_floor or not to_floor:
            continue
        try:
            x = float(item["x"])
            y = float(item["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        try:
            radius_m = float(item.get("radius_m", 1.2))
        except (TypeError, ValueError):
            radius_m = 1.2
        if not math.isfinite(radius_m) or radius_m <= 0.0:
            radius_m = 1.2
        stair_id = str(item.get("id") or f"stair_{idx}").strip() or f"stair_{idx}"
        cleaned.append(
            {
                "id": stair_id,
                "x": round(x, 3),
                "y": round(y, 3),
                "from_floor": from_floor,
                "to_floor": to_floor,
                "radius_m": round(max(0.1, radius_m), 3),
            }
        )
    return cleaned


def _sanitize_room_layouts(raw_layouts: Any) -> dict[str, dict[str, Any]]:
    cleaned: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_layouts, Mapping):
        return cleaned
    for raw_aid, raw_entry in raw_layouts.items():
        aid = str(raw_aid or "").strip()
        if not aid or not isinstance(raw_entry, Mapping):
            continue
        name = str(raw_entry.get("name") or aid).strip() or aid
        raw_fid = raw_entry.get("floor_id")
        floor_id = str(raw_fid).strip() if raw_fid else None

        poly: list[list[float]] = []
        raw_poly = raw_entry.get("polygon")
        if isinstance(raw_poly, list):
            for pt in raw_poly:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    try:
                        px = float(pt[0])
                        py = float(pt[1])
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(px) and math.isfinite(py):
                        poly.append([round(px, 3), round(py, 3)])
            if len(poly) >= 3 and poly[0] != poly[-1]:
                poly.append(list(poly[0]))

        x_val = y_val = w_val = h_val = math.nan
        try:
            if "x" in raw_entry and raw_entry["x"] is not None:
                x_val = float(raw_entry["x"])
            if "y" in raw_entry and raw_entry["y"] is not None:
                y_val = float(raw_entry["y"])
            if "width_m" in raw_entry and raw_entry["width_m"] is not None:
                w_val = float(raw_entry["width_m"])
            if "height_m" in raw_entry and raw_entry["height_m"] is not None:
                h_val = float(raw_entry["height_m"])
        except (TypeError, ValueError):
            pass

        if len(poly) >= 3:
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            if not math.isfinite(x_val):
                x_val = min_x
            if not math.isfinite(y_val):
                y_val = min_y
            if not math.isfinite(w_val) or w_val <= 0.0:
                w_val = max(0.0, max_x - min_x)
            if not math.isfinite(h_val) or h_val <= 0.0:
                h_val = max(0.0, max_y - min_y)
        elif (
            math.isfinite(x_val)
            and math.isfinite(y_val)
            and math.isfinite(w_val)
            and math.isfinite(h_val)
            and w_val > 0.0
            and h_val > 0.0
        ):
            x0 = round(x_val, 3)
            y0 = round(y_val, 3)
            x1 = round(x0 + w_val, 3)
            y1 = round(y0 + h_val, 3)
            poly = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        else:
            continue

        cleaned[aid] = {
            "name": name,
            "floor_id": floor_id,
            "polygon": poly,
            "x": round(x_val, 3),
            "y": round(y_val, 3),
            "width_m": round(max(0.0, w_val), 3),
            "height_m": round(max(0.0, h_val), 3),
        }
    return cleaned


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


def _sanitize_node_positions(raw_positions: Any) -> dict[str, dict[str, float]]:
    cleaned: dict[str, dict[str, float]] = {}
    if not isinstance(raw_positions, Mapping):
        return cleaned
    for raw_nid, raw_pos in raw_positions.items():
        nid = str(raw_nid or "").strip()
        if not nid or _is_excluded_system_node(nid):
            continue
        x_val = y_val = math.nan
        if isinstance(raw_pos, Mapping):
            try:
                x_val = float(raw_pos["x"])
                y_val = float(raw_pos["y"])
            except (KeyError, TypeError, ValueError):
                continue
        elif isinstance(raw_pos, (list, tuple)) and len(raw_pos) >= 2:
            try:
                x_val = float(raw_pos[0])
                y_val = float(raw_pos[1])
            except (TypeError, ValueError):
                continue
        if math.isfinite(x_val) and math.isfinite(y_val):
            cleaned[nid] = {"x": round(x_val, 3), "y": round(y_val, 3)}
    return cleaned


def sanitize_layout_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Extract supported manual layout override keys cleanly."""
    cleaned: dict[str, Any] = {}
    for key in ("inferred_walls", "nodes", "rooms"):
        raw = payload.get(key)
        if isinstance(raw, list):
            if key == "nodes":
                cleaned[key] = [
                    dict(item)
                    for item in raw
                    if isinstance(item, Mapping)
                    and not _is_excluded_system_node(item.get("id"))
                    and not _is_excluded_system_node(item.get("entity_id"))
                    and not _is_excluded_system_node(item.get("name"))
                ]
            else:
                cleaned[key] = [dict(item) for item in raw if isinstance(item, Mapping)]

    raw_bounds = payload.get("bounds")
    if isinstance(raw_bounds, Mapping):
        bounds: dict[str, float] = {}
        for dim in ("width_m", "height_m"):
            if dim in raw_bounds:
                try:
                    val = float(raw_bounds[dim])
                    if math.isfinite(val) and val >= 0.0:
                        bounds[dim] = round(val, 3)
                except (TypeError, ValueError):
                    continue
        if bounds:
            cleaned["bounds"] = bounds

    raw_nfo = payload.get("node_floor_overrides")
    if isinstance(raw_nfo, Mapping):
        nfo: dict[str, str] = {}
        for raw_nid, raw_fid in raw_nfo.items():
            nid = str(raw_nid or "").strip()
            fid = str(raw_fid).strip() if raw_fid is not None else ""
            if nid and fid:
                nfo[nid] = fid
        cleaned["node_floor_overrides"] = nfo

    if isinstance(payload.get("floors"), list):
        cleaned["floors"] = _sanitize_floors_list(payload.get("floors"))

    if isinstance(payload.get("stairs"), list):
        cleaned["stairs"] = _sanitize_stairs_list(payload.get("stairs"))

    if isinstance(payload.get("room_layouts"), Mapping):
        cleaned["room_layouts"] = _sanitize_room_layouts(payload.get("room_layouts"))

    if isinstance(payload.get("node_positions"), Mapping):
        cleaned["node_positions"] = _sanitize_node_positions(payload.get("node_positions"))

    return cleaned


async def _default_http_get(url: str) -> dict[str, Any]:
    def _do_get() -> dict[str, Any]:
        req = urllib_request.Request(url, method="GET")
        with urllib_request.urlopen(req, timeout=2.0) as resp:
            raw = resp.read().decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Engine response must be a JSON object")
        return data

    return await asyncio.to_thread(_do_get)


async def _default_http_post(url: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")

    def _do_post() -> dict[str, Any]:
        req = urllib_request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(req, timeout=2.0) as resp:
            raw = resp.read().decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {"status": "ok"}

    return await asyncio.to_thread(_do_post)


def _parse_finite_float(raw_value: Any) -> float | None:
    """Parse a finite numeric value, rejecting empty, unknown, unavailable, and text."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
        return val if math.isfinite(val) else None
    text = str(raw_value).strip()
    if not text or text.lower() in {"unknown", "unavailable", "none", "nan", "inf", "-inf"}:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _sanitize_ingest_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Filter out non-numeric CSI/power samples before forwarding to POST /ingest."""
    sanitized = dict(payload)
    if "csi_samples" in sanitized:
        raw_csi = sanitized["csi_samples"]
        if isinstance(raw_csi, Mapping):
            clean_csi: dict[str, float] = {}
            for k, v in raw_csi.items():
                parsed = _parse_finite_float(v)
                if parsed is not None:
                    clean_csi[str(k)] = parsed
            if clean_csi:
                sanitized["csi_samples"] = clean_csi
            else:
                sanitized.pop("csi_samples", None)
    if "plug_states" in sanitized:
        raw_plugs = sanitized["plug_states"]
        if isinstance(raw_plugs, list):
            clean_plugs: list[dict[str, Any]] = []
            for item in raw_plugs:
                if not isinstance(item, Mapping):
                    continue
                entry = dict(item)
                if "power_w" in entry:
                    parsed = _parse_finite_float(entry["power_w"])
                    if parsed is None:
                        continue
                    entry["power_w"] = parsed
                clean_plugs.append(entry)
            if clean_plugs:
                sanitized["plug_states"] = clean_plugs
            else:
                sanitized.pop("plug_states", None)
    return sanitized


def _resolve_default_storage_path(hass: Any) -> Path | None:
    config = getattr(hass, "config", None)
    path_fn = getattr(config, "path", None)
    if callable(path_fn):
        try:
            return Path(path_fn(".storage", "echomap_layout.json"))
        except Exception:
            return None
    return None


class EchoMapHub:
    """In-memory streaming hub (2-5 Hz) without Recorder state persistence."""

    def __init__(
        self,
        hass: Any,
        *,
        engine_url: str = DEFAULT_ENGINE_URL,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_SECONDS,
        auto_calibration_cooldown_s: float = DEFAULT_AUTO_CALIBRATION_COOLDOWN_SECONDS,
        layout_storage_path: Path | None = None,
        http_get: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        http_post: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]]
        | None = None,
    ) -> None:
        self._hass = hass
        self._engine_url = str(engine_url).rstrip("/")
        self._poll_interval_s = max(0.02, min(0.5, float(poll_interval_s)))
        self._auto_calibration_cooldown_s = max(0.0, float(auto_calibration_cooldown_s))
        self._storage_path = (
            Path(layout_storage_path)
            if layout_storage_path is not None
            else _resolve_default_storage_path(hass)
        )
        self._http_get = http_get or _default_http_get
        self._http_post = http_post or _default_http_post

        self._subscribers: set[Callable[[dict[str, Any]], None]] = set()
        self._poll_task: asyncio.Task[None] | None = None
        self._topology_task: asyncio.Task[None] | None = None
        self._latest_snapshot: dict[str, Any] | None = None
        self._target_areas: dict[str, str | None] = {}
        self._layout_overrides: dict[str, Any] = self._load_local_layout()
        self._last_calibration_ts: float | None = None
        self._last_auto_calibration_ts: float | None = None
        self._person_states: dict[str, str] = {}
        self._person_listener_unsub: Callable[[], None] | None = None
        self._discovered_context: dict[str, Any] = {}
        self._entity_areas: dict[str, str] = {}
        self._entity_floors: dict[str, str | None] = {}
        self._area_floors: dict[str, str | None] = {}
        self._registry_unsubs: list[Callable[[], None]] = []
        self._rediscover_task: asyncio.Task[None] | None = None
        self._engine_connected: bool = False
        self._detection_thresholds: dict[str, Any] = {}
        self._engine_mode: str = "offline"
        self._state_listeners: set[Callable[[], None]] = set()
        self._zigbee_nodes: list[Any] = []
        self._entry_door_sensors: list[str] = []
        self._entry_door_set: set[str] = set()
        self._known_people: list[dict[str, Any]] = []
        self._tracked_people_opt: list[str] = []
        self._excluded_entities_opt: list[str] = []

    @property
    def known_people(self) -> list[dict[str, Any]]:
        """Return the discovered/configured HA residents."""
        return [dict(p) for p in self._known_people]

    @property
    def entry_door_sensors(self) -> list[str]:
        """Return the resolved entry door sensor entity_ids."""
        return list(self._entry_door_sensors)

    def is_entry_door(self, entity_id: str) -> bool:
        """Return True if entity_id is configured/resolved as an entry door."""
        if not entity_id:
            return False
        return str(entity_id).strip().lower() in self._entry_door_set

    def refresh_known_people_states(self) -> list[dict[str, Any]]:
        """Re-read live states for known_people from hass.states."""
        people = discover_known_people(
            self._hass,
            tracked_people=self._tracked_people_opt,
            excluded_entities=self._excluded_entities_opt,
        )
        self._known_people = people
        if self._discovered_context is not None:
            self._discovered_context["known_people"] = [dict(p) for p in people]
        return [dict(p) for p in people]

    @property
    def engine_connected(self) -> bool:
        """Return True when the EchoMap engine is reachable."""
        return self._engine_connected

    @property
    def engine_mode(self) -> str:
        """Return active engine mode ('demo', 'live', or 'offline')."""
        if not self._engine_connected:
            return "offline"
        return self._engine_mode

    def add_state_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Subscribe to hub connectivity, mode, and discovery state updates."""
        self._state_listeners.add(callback)

        def _unsub() -> None:
            self._state_listeners.discard(callback)

        return _unsub

    def _notify_state_listeners(self) -> None:
        for callback in list(self._state_listeners):
            try:
                callback()
            except Exception as err:  # pragma: no cover - listener isolation
                _LOGGER.debug("EchoMap state listener failed: %s", err)

    @property
    def discovered_context(self) -> dict[str, Any]:
        """Return the latest merged HA discovery context."""
        return dict(self._discovered_context)

    def get_entity_area(self, entity_id: str) -> str | None:
        """Return the discovered HA area_id associated with an entity_id, if known."""
        if not entity_id:
            return None
        return self._entity_areas.get(str(entity_id).strip())

    def get_entity_floor(self, entity_id: str) -> str | None:
        """Return the discovered HA floor_id associated with an entity_id, if known."""
        if not entity_id:
            return None
        return self._entity_floors.get(str(entity_id).strip())

    @property
    def engine_url(self) -> str:
        """Return the configured EchoMap Add-on engine URL."""
        return self._engine_url

    @property
    def poll_interval_s(self) -> float:
        """Return the configured polling interval in seconds."""
        return self._poll_interval_s

    @property
    def latest_snapshot(self) -> dict[str, Any] | None:
        """Return the most recent spatial snapshot in memory."""
        return dict(self._latest_snapshot) if self._latest_snapshot is not None else None

    @property
    def layout_overrides(self) -> dict[str, Any]:
        """Return a shallow copy of locally cached layout overrides."""
        return dict(self._layout_overrides)

    def _load_local_layout(self) -> dict[str, Any]:
        if self._storage_path is None or not self._storage_path.exists():
            return {}
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, Mapping):
            return {}
        return sanitize_layout_payload(raw)

    def _save_local_layout(self, layout: Mapping[str, Any]) -> None:
        if self._storage_path is None:
            return
        self._storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._storage_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")

    def _apply_overrides(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        merged = dict(snapshot)
        for key in _LAYOUT_KEYS:
            if key in self._layout_overrides:
                val = self._layout_overrides[key]
                merged[key] = (
                    [dict(item) for item in val]
                    if isinstance(val, list)
                    else dict(val)
                )

        elev_by_floor: dict[str, float] = {}
        for floor in merged.get("floors", []):
            if isinstance(floor, Mapping) and floor.get("floor_id"):
                fid = str(floor["floor_id"])
                try:
                    elev_by_floor[fid] = float(
                        floor.get("elevation_m", float(floor.get("level", 0)) * 2.7)
                    )
                except (TypeError, ValueError):
                    elev_by_floor[fid] = 0.0

        room_layouts = self._layout_overrides.get("room_layouts")
        if isinstance(room_layouts, Mapping) and room_layouts:
            base_rooms = [
                dict(r) for r in (merged.get("rooms") or []) if isinstance(r, Mapping)
            ]
            rooms_by_area: dict[str, int] = {
                str(r["area_id"]): idx
                for idx, r in enumerate(base_rooms)
                if r.get("area_id")
            }
            for aid, layout in room_layouts.items():
                if not isinstance(layout, Mapping):
                    continue
                aid_str = str(aid).strip()
                if not aid_str:
                    continue
                if aid_str in rooms_by_area:
                    room = base_rooms[rooms_by_area[aid_str]]
                else:
                    room = {"area_id": aid_str}
                    rooms_by_area[aid_str] = len(base_rooms)
                    base_rooms.append(room)
                if layout.get("name"):
                    room["name"] = str(layout["name"])
                if "floor_id" in layout:
                    raw_fid = layout.get("floor_id")
                    room["floor_id"] = str(raw_fid).strip() if raw_fid else None
                if isinstance(layout.get("polygon"), list):
                    room["polygon"] = [list(p) for p in layout["polygon"]]
                for num_k in ("x", "y", "width_m", "height_m"):
                    if num_k in layout:
                        room[num_k] = layout[num_k]
                if "floors" in merged:
                    rfid = room.get("floor_id")
                    room["z"] = round(elev_by_floor.get(rfid, 0.0), 3) if rfid else 0.0
            merged["rooms"] = base_rooms

        node_positions = self._layout_overrides.get("node_positions")
        if isinstance(node_positions, Mapping) and node_positions:
            base_nodes = [
                dict(n)
                for n in (merged.get("nodes") or [])
                if isinstance(n, Mapping)
                and not _is_excluded_system_node(n.get("id"))
                and not _is_excluded_system_node(n.get("entity_id"))
            ]
            had_base_nodes = bool(base_nodes)
            nodes_by_id: dict[str, int] = {
                str(n["id"]): idx for idx, n in enumerate(base_nodes) if n.get("id")
            }
            for raw_nid, pos in node_positions.items():
                nid = str(raw_nid or "").strip()
                if not nid or _is_excluded_system_node(nid) or not isinstance(pos, Mapping):
                    continue
                try:
                    nx = round(float(pos["x"]), 3)
                    ny = round(float(pos["y"]), 3)
                except (KeyError, TypeError, ValueError):
                    continue
                if not (math.isfinite(nx) and math.isfinite(ny)):
                    continue
                if nid in nodes_by_id:
                    base_nodes[nodes_by_id[nid]]["x"] = nx
                    base_nodes[nodes_by_id[nid]]["y"] = ny
                elif not had_base_nodes:
                    nodes_by_id[nid] = len(base_nodes)
                    base_nodes.append({"id": nid, "x": nx, "y": ny})
            merged["nodes"] = base_nodes

        nfo = self._layout_overrides.get("node_floor_overrides")
        if isinstance(nfo, Mapping) or "floors" in merged or "node_floor_overrides" in merged:
            active_nfo = dict(nfo) if isinstance(nfo, Mapping) else dict(merged.get("node_floor_overrides") or {})

            raw_nodes = merged.get("nodes")
            if isinstance(raw_nodes, list):
                updated_nodes: list[dict[str, Any]] = []
                unassigned: list[str] = []
                for node in raw_nodes:
                    if not isinstance(node, Mapping):
                        continue
                    item = dict(node)
                    nid = str(item.get("id") or "")
                    base_floor = item.get("ha_floor_id", item.get("floor_id"))
                    resolved_floor = active_nfo.get(nid) if nid in active_nfo else base_floor
                    resolved_floor = str(resolved_floor).strip() if resolved_floor else None
                    if resolved_floor or "floor_id" in item or isinstance(nfo, Mapping):
                        item["floor_id"] = resolved_floor
                        item["z"] = round(elev_by_floor.get(resolved_floor, 0.0), 3) if resolved_floor else 0.0
                    if nid and not item.get("floor_id"):
                        unassigned.append(nid)
                    updated_nodes.append(item)
                merged["nodes"] = updated_nodes
                if "unassigned_nodes" in merged or isinstance(nfo, Mapping) or "floors" in merged:
                    merged["unassigned_nodes"] = sorted(unassigned)

        if (isinstance(room_layouts, Mapping) and room_layouts) or (
            isinstance(node_positions, Mapping) and node_positions
        ):
            xs: list[float] = []
            ys: list[float] = []
            for room in merged.get("rooms", []):
                if isinstance(room, Mapping) and isinstance(room.get("polygon"), list):
                    for pt in room["polygon"]:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            try:
                                xs.append(float(pt[0]))
                                ys.append(float(pt[1]))
                            except (TypeError, ValueError):
                                pass
            for node in merged.get("nodes", []):
                if isinstance(node, Mapping) and "x" in node and "y" in node:
                    try:
                        xs.append(float(node["x"]))
                        ys.append(float(node["y"]))
                    except (TypeError, ValueError):
                        pass
            if xs and ys:
                cur_bounds = dict(merged.get("bounds") or {})
                cur_w = float(cur_bounds.get("width_m", 0.0) or 0.0)
                cur_h = float(cur_bounds.get("height_m", 0.0) or 0.0)
                merged["bounds"] = {
                    "width_m": round(max(cur_w, max(xs) + 0.6), 3),
                    "height_m": round(max(cur_h, max(ys) + 0.6), 3),
                }
        return merged

    def _notify_subscribers(self, snapshot: dict[str, Any]) -> None:
        for callback in list(self._subscribers):
            try:
                callback(snapshot)
            except Exception as err:  # pragma: no cover - subscriber isolation
                _LOGGER.debug("EchoMap subscriber callback failed: %s", err)

    def _detect_zone_crossings(self, snapshot: Mapping[str, Any]) -> None:
        targets = snapshot.get("targets", [])
        if not isinstance(targets, list):
            return
        timestamp = snapshot.get("timestamp")
        bus = getattr(self._hass, "bus", None)
        async_fire = getattr(bus, "async_fire", None)

        for target in targets:
            if not isinstance(target, Mapping):
                continue
            raw_id = target.get("id")
            if not raw_id:
                continue
            target_id = str(raw_id)
            raw_zone = target.get("subzone_id") or target.get("area_id")
            new_area = str(raw_zone).strip() if raw_zone else None

            if target_id in self._target_areas:
                prev_area = self._target_areas[target_id]
                if prev_area != new_area and callable(async_fire):
                    async_fire(
                        EVENT_ZONE_CROSSED,
                        {
                            "target_id": target_id,
                            "from_area": prev_area,
                            "to_area": new_area,
                            "timestamp": timestamp,
                        },
                    )

            self._target_areas[target_id] = new_area

    def ingest_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Apply layout overrides, detect zone crossings, and notify listeners."""
        merged = (
            self._apply_overrides(snapshot)
            if self._layout_overrides
            else dict(snapshot)
        )
        self._latest_snapshot = merged
        raw_mode = snapshot.get("mode")
        mode_str = str(raw_mode).strip().lower() if raw_mode is not None else ""
        if mode_str in {"demo", "live"}:
            self._engine_connected = True
            self._engine_mode = mode_str
        elif mode_str == "offline":
            self._engine_connected = False
            self._engine_mode = "offline"
        elif snapshot.get("demo_mode") is True:
            self._engine_connected = True
            self._engine_mode = "demo"
        elif snapshot.get("demo_mode") is False:
            self._engine_connected = True
            self._engine_mode = "live"
        else:
            self._engine_connected = True
            if self._engine_mode == "offline":
                self._engine_mode = "live"
        self._detect_zone_crossings(merged)
        self._notify_subscribers(merged)
        self._notify_state_listeners()
        return merged

    async def async_fetch_snapshot(self) -> dict[str, Any]:
        """Fetch one snapshot from the engine HTTP endpoint and notify subscribers."""
        url = f"{self._engine_url}/snapshot"
        try:
            snapshot = await self._http_get(url)
        except (OSError, urllib_error.URLError, ValueError, TimeoutError):
            self._engine_connected = False
            self._engine_mode = "offline"
            self._notify_state_listeners()
            raise
        return self.ingest_snapshot(snapshot)

    async def async_subscribe(
        self,
        callback: Callable[[dict[str, Any]], None],
        *,
        emit_initial: bool = False,
    ) -> Callable[[], None]:
        """Subscribe a listener to 2-5 Hz map snapshots."""
        self._subscribers.add(callback)
        if emit_initial and self._latest_snapshot is not None:
            callback(self._latest_snapshot)

        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())

        def _unsubscribe() -> None:
            self._subscribers.discard(callback)
            if not self._subscribers and self._poll_task is not None:
                self._poll_task.cancel()
                self._poll_task = None

        return _unsubscribe

    async def _poll_loop(self) -> None:
        try:
            while self._subscribers:
                try:
                    await self.async_fetch_snapshot()
                except (OSError, urllib_error.URLError, ValueError, TimeoutError) as err:
                    _LOGGER.debug("EchoMap engine poll failed: %s", err)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # pragma: no cover - defensive loop guard
                    _LOGGER.debug("Unexpected EchoMap poll error: %s", err)
                await asyncio.sleep(self._poll_interval_s)
        except asyncio.CancelledError:
            return

    async def async_save_layout(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Persist manual layout adjustments to the Add-on and/or local HA storage."""
        sanitized = sanitize_layout_payload(payload)
        merged_overrides = dict(self._layout_overrides)
        for key, val in sanitized.items():
            if key in {"room_layouts", "node_positions"} and isinstance(val, Mapping):
                prev = merged_overrides.get(key)
                combined = dict(prev) if isinstance(prev, Mapping) else {}
                combined.update(
                    {k: dict(v) if isinstance(v, Mapping) else v for k, v in val.items()}
                )
                merged_overrides[key] = combined
            else:
                merged_overrides[key] = val
        self._layout_overrides = merged_overrides
        self._save_local_layout(merged_overrides)

        synced_to_engine = False
        try:
            await self._http_post(f"{self._engine_url}/layout", sanitized)
            synced_to_engine = True
        except Exception as err:
            _LOGGER.warning(
                "Could not sync layout overrides to engine (%s); kept local HA copy.",
                err,
            )

        if self._latest_snapshot is not None:
            self._latest_snapshot = self._apply_overrides(self._latest_snapshot)
            self._notify_subscribers(self._latest_snapshot)
        self._notify_state_listeners()

        return {
            "saved": True,
            "synced_to_engine": synced_to_engine,
            "layout": merged_overrides,
        }

    @property
    def last_calibration_ts(self) -> float | None:
        """Return timestamp of the last calibration request."""
        return self._last_calibration_ts

    async def async_calibrate(self, *, reason: str = "manual") -> dict[str, Any]:
        """Trigger engine baseline calibration via POST /calibrate."""
        resp = await self._http_post(
            f"{self._engine_url}/calibrate",
            {"reason": str(reason or "manual")},
        )
        raw_ts = resp.get("timestamp")
        try:
            self._last_calibration_ts = float(raw_ts) if raw_ts is not None else round(time.time(), 3)
        except (TypeError, ValueError):
            self._last_calibration_ts = round(time.time(), 3)
        return dict(resp)

    async def async_push_ingest(
        self, payload: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Push live sensor/topology observations to POST /ingest without raising on network loss."""
        if not isinstance(payload, Mapping) or not payload:
            return None
        sanitized = _sanitize_ingest_payload(payload)
        if not sanitized:
            return None
        try:
            resp = await self._http_post(f"{self._engine_url}/ingest", sanitized)
            if not self._engine_connected:
                self._engine_connected = True
                if self._engine_mode == "offline":
                    self._engine_mode = "live"
                self._notify_state_listeners()
            return dict(resp) if isinstance(resp, Mapping) else {"status": "ingested"}
        except (OSError, urllib_error.URLError, ValueError, TimeoutError) as err:
            _LOGGER.debug("EchoMap ingest push deferred (engine unreachable): %s", err)
            if self._engine_connected or self._engine_mode != "offline":
                self._engine_connected = False
                self._engine_mode = "offline"
                self._notify_state_listeners()
            return None
        except Exception as err:  # pragma: no cover - defensive guard
            _LOGGER.warning("Unexpected EchoMap ingest error: %s", err)
            return None

    async def async_ingest_topology_snapshot(
        self, topo_snapshot: Any
    ) -> dict[str, Any] | None:
        """Deduplicate Zigbee nodes and push name-resolved LQI matrix to POST /ingest."""
        if topo_snapshot is None:
            return None

        topo_nodes = getattr(topo_snapshot, "nodes", None)
        if topo_nodes:
            self._zigbee_nodes = (
                list(topo_nodes.values())
                if isinstance(topo_nodes, Mapping)
                else list(topo_nodes)
            )
            if self._discovered_context:
                deduped_nodes = deduplicate_nodes_with_zigbee(
                    self._discovered_context.get("nodes", []),
                    self._zigbee_nodes,
                )
                self._discovered_context["nodes"] = deduped_nodes
                self._notify_state_listeners()
                if self._discovered_context.get("rooms") or self._discovered_context.get("floors"):
                    await self.async_push_ingest({"nodes": deduped_nodes})

        lqi_matrix = resolve_lqi_matrix_by_device_name(
            topo_snapshot,
            known_nodes=self._discovered_context.get("nodes", [])
            if self._discovered_context
            else None,
            hass=self._hass,
        )
        if not lqi_matrix:
            return None
        serialized = {
            f"{a}|{b}": round(float(val), 3) for (a, b), val in lqi_matrix.items()
        }
        return await self.async_push_ingest({"lqi_matrix": serialized})

    async def async_push_topology(
        self,
        collector: Any,
        *,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Collect Zigbee LQI matrix and forward non-empty topology to POST /ingest."""
        if collector is None:
            return None
        try:
            topo_snapshot = await collector.async_collect(force=force)
        except Exception as err:
            _LOGGER.debug("EchoMap topology collection skipped: %s", err)
            return None

        return await self.async_ingest_topology_snapshot(topo_snapshot)

    def start_topology_polling(
        self,
        collector: Any,
        *,
        interval_s: float = DEFAULT_LQI_POLL_INTERVAL,
    ) -> Callable[[], None]:
        """Start periodic non-blocking Zigbee topology collection & ingestion."""
        if collector is None:
            return lambda: None
        effective_interval = max(10.0, float(interval_s))

        if self._topology_task is not None and not self._topology_task.done():
            self._topology_task.cancel()

        async def _topology_loop() -> None:
            try:
                while True:
                    await self.async_push_topology(collector, force=False)
                    await asyncio.sleep(effective_interval)
            except asyncio.CancelledError:
                return

        self._topology_task = asyncio.create_task(_topology_loop())

        def _stop_topology() -> None:
            if self._topology_task is not None:
                self._topology_task.cancel()
                self._topology_task = None

        return _stop_topology

    async def async_handle_person_state_change(
        self,
        entity_id: str,
        new_state: str,
        *,
        all_person_states: Mapping[str, str] | None = None,
        now: float | None = None,
    ) -> bool:
        """Trigger silent recalibration when all person.* entities are not_home."""
        eid = str(entity_id or "").strip().lower()
        if not eid.startswith("person."):
            return False

        if all_person_states is not None:
            for p_id, p_state in all_person_states.items():
                norm_id = str(p_id).strip().lower()
                if norm_id.startswith("person."):
                    self._person_states[norm_id] = str(p_state or "").strip().lower()
        else:
            states_mgr = getattr(self._hass, "states", None)
            async_all = getattr(states_mgr, "async_all", None)
            if callable(async_all):
                try:
                    for state_obj in async_all("person"):
                        p_id = str(getattr(state_obj, "entity_id", "")).strip().lower()
                        if p_id.startswith("person."):
                            self._person_states[p_id] = (
                                str(getattr(state_obj, "state", "") or "").strip().lower()
                            )
                except Exception:  # pragma: no cover - defensive HA guard
                    pass

        self._person_states[eid] = str(new_state or "").strip().lower()
        if not self._person_states or not all(
            st == "not_home" for st in self._person_states.values()
        ):
            return False

        ts = float(time.time() if now is None else now)
        if (
            self._last_auto_calibration_ts is not None
            and (ts - self._last_auto_calibration_ts) < self._auto_calibration_cooldown_s
        ):
            return False

        self._last_auto_calibration_ts = ts
        try:
            await self.async_calibrate(reason="all_persons_away")
        except Exception as err:
            _LOGGER.warning("Silent auto-calibration failed: %s", err)
        return True

    def attach_person_away_listener(self) -> Callable[[], None]:
        """Listen to Home Assistant state_changed events for person.* entities."""
        bus = getattr(self._hass, "bus", None)
        async_listen = getattr(bus, "async_listen", None)
        if not callable(async_listen):
            return lambda: None

        def _on_state_changed(event: Any) -> None:
            data = getattr(event, "data", None)
            if not isinstance(data, Mapping):
                return
            entity_id = str(data.get("entity_id") or "")
            if not entity_id.lower().startswith("person."):
                return
            new_state_obj = data.get("new_state")
            state_val = getattr(new_state_obj, "state", new_state_obj)
            if state_val is None:
                return
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(
                    self.async_handle_person_state_change(entity_id, str(state_val))
                )
            except RuntimeError:  # pragma: no cover
                pass

        unsub = async_listen("state_changed", _on_state_changed)
        self._person_listener_unsub = unsub if callable(unsub) else None
        return unsub if callable(unsub) else (lambda: None)

    def set_detection_thresholds(self, thresholds: Mapping[str, Any] | None) -> None:
        """Configure detection thresholds to push to the engine."""
        cleaned: dict[str, Any] = {}
        if isinstance(thresholds, Mapping):
            for key, raw in thresholds.items():
                k = str(key).strip()
                if k == "csi_ftm_only":
                    cleaned[k] = bool(raw)
                    continue
                val = _parse_finite_float(raw)
                if val is not None:
                    cleaned[k] = val
        self._detection_thresholds = cleaned

    def build_context_ingest_payload(self) -> dict[str, Any]:
        """Build initial rooms + current sensor states payload for POST /ingest."""
        ctx = self._discovered_context
        if not ctx:
            return {}

        payload: dict[str, Any] = {}
        floors = ctx.get("floors", [])
        if isinstance(floors, list) and floors:
            payload["floors"] = [dict(f) for f in floors if isinstance(f, Mapping)]

        rooms = ctx.get("rooms", [])
        if isinstance(rooms, list) and rooms:
            payload["rooms"] = [dict(r) for r in rooms if isinstance(r, Mapping)]

        csi_ftm_only = bool(self._detection_thresholds.get("csi_ftm_only", False))
        nodes = ctx.get("nodes", [])
        if isinstance(nodes, list) and nodes:
            payload["nodes"] = [
                dict(n)
                for n in nodes
                if isinstance(n, Mapping)
                and (not csi_ftm_only or str(n.get("kind") or "").lower() != "plug")
            ]

        entry_doors = ctx.get("entry_door_sensors", [])
        if isinstance(entry_doors, list):
            payload["entry_door_sensors"] = [str(e) for e in entry_doors if str(e).strip()]

        refreshed_people = self.refresh_known_people_states()
        if refreshed_people or self._tracked_people_opt:
            payload["known_people"] = refreshed_people

        if self._detection_thresholds:
            payload["detection_thresholds"] = dict(self._detection_thresholds)

        states = getattr(self._hass, "states", None)
        get_state = getattr(states, "get", None)
        if callable(get_state):
            door_events: list[dict[str, Any]] = []
            plug_states: list[dict[str, Any]] = []
            csi_samples: dict[str, float] = {}

            for eid in ctx.get("deterministic_entities", []):
                state_obj = get_state(eid)
                if state_obj is None:
                    continue
                raw_state = str(getattr(state_obj, "state", "") or "").strip()
                low_state = raw_state.lower()
                if low_state in {"", "unknown", "unavailable"}:
                    continue
                if str(eid).startswith("binary_sensor."):
                    door_item: dict[str, Any] = {
                        "door_id": str(eid),
                        "is_open": low_state in {"on", "open", "true", "1"},
                        "is_entry_door": self.is_entry_door(str(eid)),
                    }
                    area_id = self.get_entity_area(str(eid))
                    if area_id:
                        door_item["area_id"] = area_id
                    floor_id = self.get_entity_floor(str(eid))
                    if floor_id:
                        door_item["floor_id"] = floor_id
                    door_events.append(door_item)
                else:
                    attrs = getattr(state_obj, "attributes", None)
                    attr_area = (
                        str(attrs.get("area_id")).strip()
                        if isinstance(attrs, Mapping) and attrs.get("area_id")
                        else None
                    )
                    area_id = self.get_entity_area(str(eid)) or attr_area or "default"
                    floor_id = self.get_entity_floor(str(eid))
                    power_w = _parse_finite_float(raw_state)
                    if power_w is None:
                        if str(eid).startswith("switch."):
                            if low_state in {"on", "true", "1"}:
                                power_w = 20.0
                            elif low_state in {"off", "false", "0"}:
                                power_w = 0.0
                            else:
                                continue
                        else:
                            continue
                    plug_item: dict[str, Any] = {
                        "entity_id": str(eid),
                        "area_id": area_id,
                        "power_w": power_w,
                    }
                    if floor_id is not None:
                        plug_item["floor_id"] = floor_id
                    plug_states.append(plug_item)

            unavailable_sensors: list[str] = []
            for eid in ctx.get("csi_sensors", []):
                state_obj = get_state(eid)
                if state_obj is None:
                    unavailable_sensors.append(str(eid))
                    continue
                raw_csi_state = str(getattr(state_obj, "state", "") or "").strip().lower()
                if raw_csi_state in {"", "unknown", "unavailable"}:
                    unavailable_sensors.append(str(eid))
                    continue
                parsed_csi = _parse_finite_float(getattr(state_obj, "state", None))
                if parsed_csi is not None:
                    csi_samples[str(eid)] = parsed_csi

            if door_events:
                payload["door_events"] = door_events
            if plug_states and not csi_ftm_only:
                payload["plug_states"] = plug_states
            if unavailable_sensors:
                payload["unavailable_sensors"] = unavailable_sensors
            if csi_samples:
                payload["csi_samples"] = csi_samples

        return payload

    async def async_refresh_discovery(
        self,
        *,
        auto_discover: bool = True,
        excluded_entities: Iterable[str] | None = None,
        manual_rooms: Iterable[str] = (),
        manual_deterministic: Iterable[str] = (),
        manual_csi: Iterable[str] = (),
        entry_door_sensors: Iterable[str] = (),
        tracked_people: Iterable[str] = (),
        on_updated: Callable[[dict[str, Any]], Any] | None = None,
        push_to_engine: bool = True,
    ) -> dict[str, Any]:
        """Discover HA context, merge with options, notify callbacks, and push to engine."""
        self._tracked_people_opt = [
            str(e).strip() for e in tracked_people if str(e or "").strip()
        ]
        self._excluded_entities_opt = [
            str(e).strip() for e in (excluded_entities or ()) if str(e or "").strip()
        ]
        discovered = (
            await async_discover_ha_context(
                self._hass, excluded_entities=excluded_entities
            )
            if auto_discover
            else {}
        )
        known_people = discover_known_people(
            self._hass,
            tracked_people=self._tracked_people_opt,
            excluded_entities=excluded_entities,
        )
        merged = merge_discovery_with_options(
            discovered,
            auto_discover=auto_discover,
            excluded_entities=excluded_entities,
            manual_rooms=manual_rooms,
            manual_deterministic=manual_deterministic,
            manual_csi=manual_csi,
            entry_door_sensors=entry_door_sensors,
            tracked_people=self._tracked_people_opt,
            known_people=known_people,
            zigbee_nodes=self._zigbee_nodes if self._zigbee_nodes else None,
        )
        self._discovered_context = merged
        self._entity_areas = dict(merged.get("entity_areas", {}))
        self._entity_floors = dict(merged.get("entity_floors", {}))
        self._area_floors = dict(merged.get("area_floors", {}))
        self._entry_door_sensors = list(merged.get("entry_door_sensors", []))
        self._entry_door_set = {eid.lower() for eid in self._entry_door_sensors}
        self._known_people = [dict(p) for p in merged.get("known_people", [])]

        if callable(on_updated):
            on_updated(merged)
        self._notify_state_listeners()

        if push_to_engine:
            payload = self.build_context_ingest_payload()
            if payload:
                await self.async_push_ingest(payload)

        return merged

    def attach_registry_listeners(
        self,
        refresh_coro_factory: Callable[[], Awaitable[Any]],
        *,
        debounce_s: float = DEFAULT_DISCOVERY_DEBOUNCE_SECONDS,
    ) -> Callable[[], None]:
        """Listen to entity/area registry updates with debounce and trigger rediscovery."""
        bus = getattr(self._hass, "bus", None)
        async_listen = getattr(bus, "async_listen", None)
        if not callable(async_listen):
            return lambda: None

        delay = max(0.0, float(debounce_s))

        def _on_registry_event(_event: Any) -> None:
            if self._rediscover_task is not None and not self._rediscover_task.done():
                self._rediscover_task.cancel()

            async def _debounced_refresh() -> None:
                try:
                    if delay > 0.0:
                        await asyncio.sleep(delay)
                    await refresh_coro_factory()
                except asyncio.CancelledError:
                    return
                except Exception as err:  # pragma: no cover - defensive guard
                    _LOGGER.debug("Registry rediscovery failed: %s", err)

            try:
                loop = asyncio.get_running_loop()
                self._rediscover_task = loop.create_task(_debounced_refresh())
            except RuntimeError:  # pragma: no cover
                pass

        unsub_entity = async_listen("entity_registry_updated", _on_registry_event)
        unsub_device = async_listen("device_registry_updated", _on_registry_event)
        unsub_area = async_listen("area_registry_updated", _on_registry_event)
        unsub_floor = async_listen("floor_registry_updated", _on_registry_event)
        local_unsubs = [
            u
            for u in (unsub_entity, unsub_device, unsub_area, unsub_floor)
            if callable(u)
        ]
        self._registry_unsubs.extend(local_unsubs)

        def _unsub_all() -> None:
            if self._rediscover_task is not None and not self._rediscover_task.done():
                self._rediscover_task.cancel()
                self._rediscover_task = None
            for unsub in local_unsubs:
                try:
                    unsub()
                except Exception:  # pragma: no cover
                    pass
                if unsub in self._registry_unsubs:
                    self._registry_unsubs.remove(unsub)

        return _unsub_all

    async def async_stop(self, *_args: Any) -> None:
        """Stop background polling and clear active subscribers."""
        self._subscribers.clear()
        self._state_listeners.clear()
        self._target_areas.clear()
        if self._rediscover_task is not None:
            self._rediscover_task.cancel()
            try:
                await self._rediscover_task
            except asyncio.CancelledError:
                pass
            self._rediscover_task = None
        for unsub in list(self._registry_unsubs):
            try:
                unsub()
            except Exception:  # pragma: no cover
                pass
        self._registry_unsubs.clear()
        if callable(self._person_listener_unsub):
            try:
                self._person_listener_unsub()
            except Exception:  # pragma: no cover
                pass
            self._person_listener_unsub = None
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        if self._topology_task is not None:
            self._topology_task.cancel()
            try:
                await self._topology_task
            except asyncio.CancelledError:
                pass
            self._topology_task = None
