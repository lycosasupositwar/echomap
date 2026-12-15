"""Lightweight asyncio HTTP server and layout override persistence for EchoMap."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from pathlib import Path
import time
from typing import Any, Callable, Mapping

DEFAULT_LAYOUT_OVERRIDES_PATH = Path("/data/layout_overrides.json")
ALLOWED_LAYOUT_KEYS = (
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
_MAX_BODY_BYTES = 1024 * 1024
_LOGGER = logging.getLogger("echomap_engine.server")

_STATUS_TEXT = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    413: "Payload Too Large",
    500: "Internal Server Error",
}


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


def sanitize_layout_overrides(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Extract and validate supported manual layout overrides from a payload."""
    if not isinstance(payload, Mapping):
        return {}

    cleaned: dict[str, Any] = {}
    for key in ("inferred_walls", "nodes", "rooms"):
        raw_list = payload.get(key)
        if isinstance(raw_list, list):
            if key == "nodes":
                cleaned[key] = [
                    dict(item)
                    for item in raw_list
                    if isinstance(item, Mapping)
                    and not _is_excluded_system_node(item.get("id"))
                    and not _is_excluded_system_node(item.get("entity_id"))
                    and not _is_excluded_system_node(item.get("name"))
                ]
            else:
                cleaned[key] = [dict(item) for item in raw_list if isinstance(item, Mapping)]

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
            if nid and fid and not _is_excluded_system_node(nid):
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


def merge_layout_overrides(
    existing: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge incoming sanitized layout overrides into existing overrides."""
    merged = dict(existing)
    for key, val in incoming.items():
        if key in {"room_layouts", "node_positions"} and isinstance(val, Mapping):
            prev = existing.get(key)
            combined = dict(prev) if isinstance(prev, Mapping) else {}
            combined.update({k: dict(v) if isinstance(v, Mapping) else v for k, v in val.items()})
            merged[key] = combined
        else:
            merged[key] = val
    return merged


def load_layout_overrides(
    path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> dict[str, Any]:
    """Load persisted manual layout overrides from disk safely."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.warning("Unable to read layout overrides %s (%s)", path, err)
        return {}
    if not isinstance(raw, Mapping):
        return {}
    return sanitize_layout_overrides(raw)


def save_layout_overrides(
    payload: Mapping[str, Any],
    path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> dict[str, Any]:
    """Persist sanitized manual layout overrides to disk."""
    cleaned = sanitize_layout_overrides(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
    return cleaned


def apply_layout_overrides(
    snapshot: Mapping[str, Any],
    overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay persisted manual walls/nodes/rooms/bounds/floors/stairs onto a map snapshot."""
    result = dict(snapshot)
    if not overrides:
        return result
    for key in ALLOWED_LAYOUT_KEYS:
        if key not in overrides:
            continue
        val = overrides[key]
        if isinstance(val, list):
            result[key] = [dict(item) if isinstance(item, Mapping) else item for item in val]
        elif isinstance(val, Mapping):
            result[key] = dict(val)

    has_nfo_override = "node_floor_overrides" in overrides
    nodes_from_override = "nodes" in overrides
    override_nodes_have_floor = nodes_from_override and any(
        isinstance(n, Mapping) and ("floor_id" in n or "z" in n)
        for n in (overrides.get("nodes") or [])
    )
    is_multifloor_ctx = (
        "floors" in result
        or "node_floor_overrides" in result
        or has_nfo_override
        or "stairs" in overrides
    )

    elev_by_floor: dict[str, float] = {}
    for floor in result.get("floors", []):
        if isinstance(floor, Mapping) and floor.get("floor_id"):
            fid = str(floor["floor_id"])
            try:
                elev_by_floor[fid] = float(
                    floor.get("elevation_m", float(floor.get("level", 0)) * 2.7)
                )
            except (TypeError, ValueError):
                elev_by_floor[fid] = 0.0

    # Overlay room_layouts onto snapshot rooms
    room_layouts = overrides.get("room_layouts")
    if isinstance(room_layouts, Mapping) and room_layouts:
        result["room_layouts"] = {
            str(k): dict(v) for k, v in room_layouts.items() if isinstance(v, Mapping)
        }
        base_rooms = [
            dict(r) for r in (result.get("rooms") or []) if isinstance(r, Mapping)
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
            if is_multifloor_ctx:
                rfid = room.get("floor_id")
                room["z"] = round(elev_by_floor.get(rfid, 0.0), 3) if rfid else 0.0
        result["rooms"] = base_rooms

    # Overlay node_positions onto snapshot nodes
    node_positions = overrides.get("node_positions")
    if isinstance(node_positions, Mapping) and node_positions:
        clean_positions = {
            str(k): dict(v)
            for k, v in node_positions.items()
            if isinstance(v, Mapping) and not _is_excluded_system_node(k)
        }
        result["node_positions"] = clean_positions
        base_nodes = [
            dict(n)
            for n in (result.get("nodes") or [])
            if isinstance(n, Mapping)
            and not _is_excluded_system_node(n.get("id"))
            and not _is_excluded_system_node(n.get("entity_id"))
        ]
        had_base_nodes = bool(base_nodes)
        nodes_by_id: dict[str, int] = {
            str(n["id"]): idx
            for idx, n in enumerate(base_nodes)
            if n.get("id")
        }
        for raw_nid, pos in clean_positions.items():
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
                node_obj = base_nodes[nodes_by_id[nid]]
                node_obj["x"] = nx
                node_obj["y"] = ny
            elif not had_base_nodes:
                node_obj = {"id": nid, "x": nx, "y": ny}
                nodes_by_id[nid] = len(base_nodes)
                base_nodes.append(node_obj)
        result["nodes"] = base_nodes

    if is_multifloor_ctx and (
        not nodes_from_override or override_nodes_have_floor or has_nfo_override
    ):
        active_nfo = (
            dict(overrides["node_floor_overrides"])
            if has_nfo_override and isinstance(overrides["node_floor_overrides"], Mapping)
            else dict(result.get("node_floor_overrides") or {})
        )
        if has_nfo_override or "node_floor_overrides" in result:
            result["node_floor_overrides"] = active_nfo

        raw_nodes = result.get("nodes")
        if isinstance(raw_nodes, list):
            updated_nodes: list[dict[str, Any]] = []
            unassigned: list[str] = []
            for node in raw_nodes:
                if not isinstance(node, Mapping):
                    continue
                item = dict(node)
                nid = str(item.get("id") or "")
                base_floor = item.get("ha_floor_id", item.get("floor_id"))
                resolved_floor = (
                    active_nfo.get(nid) if nid in active_nfo else base_floor
                )
                resolved_floor = (
                    str(resolved_floor).strip() if resolved_floor else None
                )
                item["floor_id"] = resolved_floor
                item["z"] = (
                    round(elev_by_floor.get(resolved_floor, 0.0), 3)
                    if resolved_floor
                    else 0.0
                )
                if nid and not resolved_floor:
                    unassigned.append(nid)
                updated_nodes.append(item)
            result["nodes"] = updated_nodes
            result["unassigned_nodes"] = sorted(unassigned)

    if (isinstance(room_layouts, Mapping) and room_layouts) or (
        isinstance(node_positions, Mapping) and node_positions
    ):
        xs: list[float] = []
        ys: list[float] = []
        for room in result.get("rooms", []):
            if isinstance(room, Mapping) and isinstance(room.get("polygon"), list):
                for pt in room["polygon"]:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        try:
                            xs.append(float(pt[0]))
                            ys.append(float(pt[1]))
                        except (TypeError, ValueError):
                            pass
        for node in result.get("nodes", []):
            if isinstance(node, Mapping) and "x" in node and "y" in node:
                try:
                    xs.append(float(node["x"]))
                    ys.append(float(node["y"]))
                except (TypeError, ValueError):
                    pass
        if xs and ys:
            cur_bounds = dict(result.get("bounds") or {})
            cur_w = float(cur_bounds.get("width_m", 0.0) or 0.0)
            cur_h = float(cur_bounds.get("height_m", 0.0) or 0.0)
            result["bounds"] = {
                "width_m": round(max(cur_w, max(xs) + 0.6), 3),
                "height_m": round(max(cur_h, max(ys) + 0.6), 3),
            }
    return result


class EchoMapEngineServer:
    """Asyncio HTTP/1.1 server exposing /health, /snapshot, /layout, /calibrate, and /ingest."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8765,
        snapshot_provider: Callable[[], dict[str, Any]] | None = None,
        layout_path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
        on_layout_saved: Callable[[dict[str, Any]], None] | None = None,
        on_calibrate: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        on_ingest: Callable[[Mapping[str, Any]], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._host = str(host)
        self._port = int(port)
        self._snapshot_provider = snapshot_provider
        self._layout_path = Path(layout_path)
        self._on_layout_saved = on_layout_saved
        self._on_calibrate = on_calibrate
        self._on_ingest = on_ingest
        self._layout_overrides: dict[str, Any] = load_layout_overrides(self._layout_path)
        self._latest_snapshot: dict[str, Any] | None = None
        self._server: asyncio.AbstractServer | None = None

    @property
    def host(self) -> str:
        """Return the configured bind host address."""
        return self._host

    @property
    def bound_port(self) -> int:
        """Return the active bound TCP port (useful when started with port=0)."""
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    @property
    def layout_overrides(self) -> dict[str, Any]:
        """Return a shallow copy of current manual layout overrides."""
        return dict(self._layout_overrides)

    def update_snapshot(self, snapshot: Mapping[str, Any]) -> None:
        """Update the latest cached tracking snapshot."""
        self._latest_snapshot = dict(snapshot)

    def get_snapshot(self) -> dict[str, Any]:
        """Return the latest snapshot merged with any saved layout overrides."""
        if self._snapshot_provider is not None:
            base = dict(self._snapshot_provider())
        elif self._latest_snapshot is not None:
            base = dict(self._latest_snapshot)
        else:
            base = {
                "timestamp": round(time.time(), 3),
                "bounds": {"width_m": 0.0, "height_m": 0.0},
                "rooms": [],
                "inferred_walls": [],
                "targets": [],
            }
        return apply_layout_overrides(base, self._layout_overrides)

    async def start(self) -> None:
        """Start listening for HTTP connections."""
        if self._server is not None:
            return
        self._server = await asyncio.start_server(
            self._handle_client,
            self._host,
            self._port,
        )

    async def stop(self) -> None:
        """Stop the HTTP server cleanly."""
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return

        try:
            head_text = raw_head.decode("latin-1")
            lines = head_text.split("\r\n")
            request_line = lines[0].strip()
            parts = request_line.split()
            if len(parts) < 2:
                await self._send_json(writer, 400, {"error": "malformed_request"})
                return
            method = parts[0].upper()
            path = parts[1].split("?", 1)[0]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            body_bytes = b""
            if "content-length" in headers:
                try:
                    content_len = int(headers["content-length"])
                except ValueError:
                    await self._send_json(writer, 400, {"error": "invalid_content_length"})
                    return
                if content_len < 0:
                    await self._send_json(writer, 400, {"error": "invalid_content_length"})
                    return
                if content_len > _MAX_BODY_BYTES:
                    await self._send_json(writer, 413, {"error": "payload_too_large"})
                    return
                if content_len > 0:
                    body_bytes = await asyncio.wait_for(
                        reader.readexactly(content_len), timeout=5.0
                    )

            await self._dispatch(writer, method, path, body_bytes)
        except Exception as err:  # pragma: no cover - defensive server guard
            _LOGGER.exception("Unhandled HTTP server error: %s", err)
            await self._send_json(writer, 500, {"error": "internal_server_error"})
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _dispatch(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        body_bytes: bytes,
    ) -> None:
        if path == "/health":
            if method != "GET":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            await self._send_json(
                writer,
                200,
                {
                    "status": "ok",
                    "has_snapshot": self._latest_snapshot is not None
                    or self._snapshot_provider is not None,
                    "has_layout_overrides": bool(self._layout_overrides),
                },
            )
            return

        if path == "/snapshot":
            if method != "GET":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            await self._send_json(writer, 200, self.get_snapshot())
            return

        if path == "/layout":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            sanitized_incoming = sanitize_layout_overrides(payload)
            merged_payload = merge_layout_overrides(
                self._layout_overrides, sanitized_incoming
            )
            saved = save_layout_overrides(merged_payload, self._layout_path)
            self._layout_overrides = saved
            if self._on_layout_saved is not None:
                self._on_layout_saved(dict(saved))
            if self._latest_snapshot is not None:
                self._latest_snapshot = apply_layout_overrides(
                    self._latest_snapshot, self._layout_overrides
                )
            await self._send_json(
                writer,
                200,
                {"status": "saved", "layout": saved},
            )
            return

        if path == "/calibrate":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            if self._on_calibrate is not None:
                result = dict(self._on_calibrate(payload))
                result.setdefault("status", "calibrated")
                result.setdefault("timestamp", round(time.time(), 3))
            else:
                result = {
                    "status": "calibrated",
                    "reason": str(payload.get("reason", "manual")),
                    "timestamp": round(time.time(), 3),
                }
            await self._send_json(writer, 200, result)
            return

        if path == "/ingest":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            if self._on_ingest is not None:
                raw_result = self._on_ingest(payload)
                result = dict(raw_result) if isinstance(raw_result, Mapping) else {}
                result.setdefault("status", "ingested")
                result.setdefault("timestamp", round(time.time(), 3))
            else:
                result = {
                    "status": "ingested",
                    "accepted_keys": sorted(str(k) for k in payload.keys()),
                    "timestamp": round(time.time(), 3),
                }
            await self._send_json(writer, 200, result)
            return

        await self._send_json(writer, 404, {"error": "not_found"})

    @staticmethod
    async def _send_json(
        writer: asyncio.StreamWriter,
        status_code: int,
        payload: Mapping[str, Any],
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        reason = _STATUS_TEXT.get(status_code, "OK")
        header = (
            f"HTTP/1.1 {status_code} {reason}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1")
        writer.write(header + body)
        await writer.drain()
