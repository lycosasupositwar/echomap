"""Automatic Home Assistant entity and room discovery for EchoMap."""

from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping

try:
    from homeassistant.helpers import (
        area_registry as ar,
        device_registry as dr,
        entity_registry as er,
    )
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    ar = None  # type: ignore[assignment]
    dr = None  # type: ignore[assignment]
    er = None  # type: ignore[assignment]

try:
    from homeassistant.helpers import floor_registry as fr
except ImportError:  # pragma: no cover - optional / older HA fallback
    fr = None  # type: ignore[assignment]

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DOOR_DEVICE_CLASSES = frozenset({"door", "opening", "window"})
CSI_KEYWORDS = ("csi", "ftm", "respiration", "variance")


def _normalize_excluded(excluded_entities: Iterable[str] | None) -> set[str]:
    if not excluded_entities:
        return set()
    return {
        str(entity_id).strip().lower()
        for entity_id in excluded_entities
        if str(entity_id).strip()
    }


def _safe_registry_get(reg_module: Any, hass: Any) -> Any | None:
    if reg_module is None:
        return None
    async_get = getattr(reg_module, "async_get", None)
    if not callable(async_get):
        return None
    try:
        return async_get(hass)
    except Exception as err:  # pragma: no cover - defensive HA registry guard
        _LOGGER.debug("Registry lookup failed for %s: %s", reg_module, err)
        return None


def _extract_floors(floor_reg: Any) -> list[dict[str, Any]]:
    """Extract normalized floor metadata from HA floor_registry."""
    if floor_reg is None:
        return []
    entries: Iterable[Any] = ()
    async_list = getattr(floor_reg, "async_list_floors", None)
    if callable(async_list):
        try:
            entries = async_list() or ()
        except Exception:
            entries = ()
    else:
        raw_floors = getattr(floor_reg, "floors", None)
        if isinstance(raw_floors, Mapping):
            entries = raw_floors.values()
        elif isinstance(raw_floors, Iterable):
            entries = raw_floors

    floors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for floor in entries:
        floor_id = str(
            getattr(floor, "floor_id", None) or getattr(floor, "id", "") or ""
        ).strip()
        if not floor_id or floor_id in seen_ids:
            continue
        seen_ids.add(floor_id)
        name = str(getattr(floor, "name", "") or floor_id).strip() or floor_id

        raw_level = getattr(floor, "level", None)
        try:
            level = int(raw_level) if raw_level is not None else 0
        except (TypeError, ValueError):
            level = 0

        raw_elev = getattr(floor, "elevation_m", None)
        elevation_m: float | None = None
        if raw_elev is not None:
            try:
                parsed_elev = float(raw_elev)
                if parsed_elev == parsed_elev and abs(parsed_elev) != float("inf"):
                    elevation_m = parsed_elev
            except (TypeError, ValueError):
                elevation_m = None
        if elevation_m is None:
            elevation_m = float(level) * 2.7

        floors.append(
            {
                "floor_id": floor_id,
                "name": name,
                "level": level,
                "elevation_m": round(float(elevation_m), 3),
            }
        )

    floors.sort(key=lambda item: (item["level"], item["floor_id"]))
    return floors


def _extract_areas(
    area_reg: Any,
    *,
    include_floor_id: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    if area_reg is None:
        return [], {}
    entries: Iterable[Any] = ()
    async_list = getattr(area_reg, "async_list_areas", None)
    if callable(async_list):
        try:
            entries = async_list() or ()
        except Exception:
            entries = ()
    elif isinstance(getattr(area_reg, "areas", None), Mapping):
        entries = area_reg.areas.values()

    rooms: list[dict[str, Any]] = []
    area_floors: dict[str, str | None] = {}
    seen_ids: set[str] = set()
    for area in entries:
        area_id = str(getattr(area, "id", "") or "").strip()
        if not area_id or area_id in seen_ids:
            continue
        seen_ids.add(area_id)
        name = str(getattr(area, "name", "") or area_id).strip() or area_id
        raw_floor = getattr(area, "floor_id", None)
        floor_id = str(raw_floor).strip() if raw_floor else None
        area_floors[area_id] = floor_id
        room_dict: dict[str, Any] = {"area_id": area_id, "name": name}
        if include_floor_id or floor_id is not None:
            room_dict["floor_id"] = floor_id
        rooms.append(room_dict)
    rooms.sort(key=lambda item: item["area_id"])
    return rooms, area_floors


def _iter_entity_registry_entries(entity_reg: Any) -> list[Any]:
    entities = getattr(entity_reg, "entities", None)
    if isinstance(entities, Mapping):
        return list(entities.values())
    if entities is not None and hasattr(entities, "values"):
        try:
            return list(entities.values())
        except Exception:
            pass
    if isinstance(entities, Iterable):
        return list(entities)
    return []


def _resolve_device_area(device_reg: Any, device_id: str | None) -> str | None:
    if device_reg is None or not device_id:
        return None
    async_get = getattr(device_reg, "async_get", None)
    device = None
    if callable(async_get):
        try:
            device = async_get(device_id)
        except Exception:
            device = None
    elif isinstance(getattr(device_reg, "devices", None), Mapping):
        device = device_reg.devices.get(device_id)
    if device is None:
        return None
    raw_area = getattr(device, "area_id", None)
    return str(raw_area).strip() if raw_area else None


def _resolve_device_floor(device_reg: Any, device_id: str | None) -> str | None:
    if device_reg is None or not device_id:
        return None
    async_get = getattr(device_reg, "async_get", None)
    device = None
    if callable(async_get):
        try:
            device = async_get(device_id)
        except Exception:
            device = None
    elif isinstance(getattr(device_reg, "devices", None), Mapping):
        device = device_reg.devices.get(device_id)
    if device is None:
        return None
    raw_floor = getattr(device, "floor_id", None)
    return str(raw_floor).strip() if raw_floor else None


def _get_live_state(hass: Any, entity_id: str) -> Any | None:
    states = getattr(hass, "states", None)
    get_fn = getattr(states, "get", None)
    if callable(get_fn):
        try:
            return get_fn(entity_id)
        except Exception:
            return None
    return None


def _matches_csi_keywords(
    entity_id: str,
    unique_id: str | None,
    attributes: Mapping[str, Any] | None,
) -> bool:
    haystack_parts: list[str] = [entity_id.lower()]
    if unique_id:
        haystack_parts.append(str(unique_id).lower())
    if isinstance(attributes, Mapping):
        for key, val in attributes.items():
            haystack_parts.append(str(key).lower())
            if val is not None:
                haystack_parts.append(str(val).lower())
    haystack = " ".join(haystack_parts)
    return any(keyword in haystack for keyword in CSI_KEYWORDS)


async def async_discover_ha_context(
    hass: Any,
    excluded_entities: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Discover HA floors, rooms, Wi-Fi CSI/FTM sensors, doors/windows, and power plugs."""
    excluded_set = _normalize_excluded(excluded_entities)
    floor_reg = _safe_registry_get(fr, hass)
    area_reg = _safe_registry_get(ar, hass)
    device_reg = _safe_registry_get(dr, hass)
    entity_reg = _safe_registry_get(er, hass)

    floors = _extract_floors(floor_reg)
    rooms, area_floors = _extract_areas(
        area_reg, include_floor_id=(floor_reg is not None)
    )
    rooms_by_id: dict[str, dict[str, Any]] = {r["area_id"]: r for r in rooms}

    candidates: list[dict[str, Any]] = []
    if entity_reg is not None:
        for entry in _iter_entity_registry_entries(entity_reg):
            entity_id = str(getattr(entry, "entity_id", "") or "").strip()
            if not entity_id:
                continue
            if getattr(entry, "disabled_by", None):
                continue
            platform = str(getattr(entry, "platform", "") or "").strip().lower()
            if platform == DOMAIN:
                continue

            live_state = _get_live_state(hass, entity_id)
            attrs = getattr(live_state, "attributes", None)
            attrs_map: Mapping[str, Any] = attrs if isinstance(attrs, Mapping) else {}

            device_id = getattr(entry, "device_id", None)
            raw_area = (
                getattr(entry, "area_id", None)
                or _resolve_device_area(device_reg, device_id)
                or attrs_map.get("area_id")
            )
            area_id = str(raw_area).strip() if raw_area else None
            raw_floor = (
                getattr(entry, "floor_id", None)
                or _resolve_device_floor(device_reg, device_id)
                or attrs_map.get("floor_id")
                or (area_floors.get(area_id) if area_id else None)
            )
            floor_id = str(raw_floor).strip() if raw_floor else None
            raw_dc = (
                getattr(entry, "device_class", None)
                or getattr(entry, "original_device_class", None)
                or attrs_map.get("device_class")
            )
            device_class = str(raw_dc).strip().lower() if raw_dc else ""
            raw_uid = getattr(entry, "unique_id", None) or attrs_map.get("unique_id")
            unique_id = str(raw_uid).strip() if raw_uid else None

            candidates.append(
                {
                    "entity_id": entity_id,
                    "area_id": area_id,
                    "floor_id": floor_id,
                    "device_class": device_class,
                    "platform": platform,
                    "unique_id": unique_id,
                    "attributes": attrs_map,
                }
            )
    else:
        states = getattr(hass, "states", None)
        async_all = getattr(states, "async_all", None)
        if callable(async_all):
            try:
                all_states = list(async_all() or ())
            except Exception:
                all_states = []
            for state_obj in all_states:
                entity_id = str(getattr(state_obj, "entity_id", "") or "").strip()
                if not entity_id:
                    continue
                attrs = getattr(state_obj, "attributes", None)
                attrs_map = attrs if isinstance(attrs, Mapping) else {}
                platform = str(attrs_map.get("platform") or "").strip().lower()
                if platform == DOMAIN:
                    continue
                raw_area = attrs_map.get("area_id")
                area_id = str(raw_area).strip() if raw_area else None
                raw_floor = attrs_map.get("floor_id") or (
                    area_floors.get(area_id) if area_id else None
                )
                floor_id = str(raw_floor).strip() if raw_floor else None
                raw_dc = attrs_map.get("device_class")
                device_class = str(raw_dc).strip().lower() if raw_dc else ""
                raw_uid = attrs_map.get("unique_id")
                unique_id = str(raw_uid).strip() if raw_uid else None
                candidates.append(
                    {
                        "entity_id": entity_id,
                        "area_id": area_id,
                        "floor_id": floor_id,
                        "device_class": device_class,
                        "platform": platform,
                        "unique_id": unique_id,
                        "attributes": attrs_map,
                    }
                )
                if area_reg is None and area_id and area_id not in rooms_by_id:
                    room_entry: dict[str, Any] = {"area_id": area_id, "name": area_id}
                    if floor_reg is not None or floor_id is not None:
                        room_entry["floor_id"] = floor_id
                    rooms_by_id[area_id] = room_entry

    csi_sensors: list[dict[str, Any]] = []
    door_sensors: list[dict[str, Any]] = []
    power_sensors: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    seen_node_ids: set[str] = set()
    entity_areas: dict[str, str] = {}
    entity_floors: dict[str, str | None] = {}

    for item in candidates:
        entity_id = item["entity_id"]
        if entity_id.lower() in excluded_set:
            continue
        area_id = item["area_id"]
        floor_id = item["floor_id"]
        device_class = item["device_class"]
        platform = item["platform"]
        unique_id = item["unique_id"]
        attrs_map = item["attributes"]

        if entity_id.startswith("binary_sensor.") and device_class in DOOR_DEVICE_CLASSES:
            door_sensors.append(
                {
                    "entity_id": entity_id,
                    "area_id": area_id,
                    "floor_id": floor_id,
                    "device_class": device_class,
                }
            )
            if area_id:
                entity_areas[entity_id] = area_id
            entity_floors[entity_id] = floor_id
            continue

        if entity_id.startswith("sensor.") and device_class == "power":
            power_sensors.append(
                {"entity_id": entity_id, "area_id": area_id, "floor_id": floor_id}
            )
            if area_id:
                entity_areas[entity_id] = area_id
            entity_floors[entity_id] = floor_id
            if entity_id not in seen_node_ids:
                seen_node_ids.add(entity_id)
                nodes.append(
                    {
                        "id": entity_id,
                        "entity_id": entity_id,
                        "area_id": area_id,
                        "floor_id": floor_id,
                        "kind": "plug",
                    }
                )
            continue

        if (
            entity_id.startswith("switch.")
            and platform in {"zha", "zigbee2mqtt", "mqtt"}
            and device_class in {"outlet", "switch", ""}
        ):
            if area_id:
                entity_areas[entity_id] = area_id
            entity_floors[entity_id] = floor_id
            if entity_id not in seen_node_ids:
                seen_node_ids.add(entity_id)
                nodes.append(
                    {
                        "id": entity_id,
                        "entity_id": entity_id,
                        "area_id": area_id,
                        "floor_id": floor_id,
                        "kind": "plug",
                    }
                )
            continue

        if entity_id.startswith("sensor.") and (
            platform == "esphome"
            or _matches_csi_keywords(entity_id, unique_id, attrs_map)
        ):
            csi_sensors.append(
                {"entity_id": entity_id, "area_id": area_id, "floor_id": floor_id}
            )
            if area_id:
                entity_areas[entity_id] = area_id
            entity_floors[entity_id] = floor_id
            if entity_id not in seen_node_ids:
                seen_node_ids.add(entity_id)
                nodes.append(
                    {
                        "id": entity_id,
                        "entity_id": entity_id,
                        "area_id": area_id,
                        "floor_id": floor_id,
                        "kind": "csi",
                    }
                )

    sorted_rooms = sorted(rooms_by_id.values(), key=lambda r: r["area_id"])
    csi_sensors.sort(key=lambda r: r["entity_id"])
    door_sensors.sort(key=lambda r: r["entity_id"])
    power_sensors.sort(key=lambda r: r["entity_id"])
    nodes.sort(key=lambda n: n["id"])

    return {
        "floors": floors,
        "rooms": sorted_rooms,
        "nodes": nodes,
        "csi_sensors": csi_sensors,
        "door_sensors": door_sensors,
        "power_sensors": power_sensors,
        "entity_areas": entity_areas,
        "entity_floors": entity_floors,
        "area_floors": area_floors,
    }


def _dedupe_entities(
    items: Iterable[str],
    excluded_set: set[str],
) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        eid = str(raw or "").strip()
        if not eid:
            continue
        low = eid.lower()
        if low in excluded_set or low in seen:
            continue
        seen.add(low)
        result.append(eid)
    return result


def merge_discovery_with_options(
    discovered: Mapping[str, Any] | None,
    *,
    auto_discover: bool = True,
    excluded_entities: Iterable[str] | None = None,
    manual_rooms: Iterable[str] = (),
    manual_deterministic: Iterable[str] = (),
    manual_csi: Iterable[str] = (),
) -> dict[str, Any]:
    """Merge auto-discovered HA context with manual options while respecting exclusions."""
    excluded_set = _normalize_excluded(excluded_entities)
    disc = discovered if (auto_discover and isinstance(discovered, Mapping)) else {}

    floors = [
        dict(floor)
        for floor in (disc.get("floors", []) if isinstance(disc.get("floors"), list) else [])
        if isinstance(floor, Mapping) and str(floor.get("floor_id") or "").strip()
    ]

    rooms_by_id: dict[str, dict[str, Any]] = {}
    for room in disc.get("rooms", []) if isinstance(disc.get("rooms"), list) else []:
        if not isinstance(room, Mapping):
            continue
        area_id = str(room.get("area_id") or "").strip()
        if not area_id:
            continue
        name = str(room.get("name") or area_id).strip() or area_id
        room_entry: dict[str, Any] = {"area_id": area_id, "name": name}
        if "floor_id" in room:
            raw_floor = room.get("floor_id")
            room_entry["floor_id"] = str(raw_floor).strip() if raw_floor else None
        rooms_by_id[area_id] = room_entry

    for raw_room in manual_rooms:
        area_id = str(raw_room or "").strip()
        if area_id and area_id not in rooms_by_id:
            rooms_by_id[area_id] = {"area_id": area_id, "name": area_id}

    door_sensors = [
        dict(item)
        for item in (disc.get("door_sensors", []) if isinstance(disc.get("door_sensors"), list) else [])
        if isinstance(item, Mapping)
        and str(item.get("entity_id") or "").strip().lower() not in excluded_set
    ]
    power_sensors = [
        dict(item)
        for item in (disc.get("power_sensors", []) if isinstance(disc.get("power_sensors"), list) else [])
        if isinstance(item, Mapping)
        and str(item.get("entity_id") or "").strip().lower() not in excluded_set
    ]
    csi_entries = [
        dict(item)
        for item in (disc.get("csi_sensors", []) if isinstance(disc.get("csi_sensors"), list) else [])
        if isinstance(item, Mapping)
        and str(item.get("entity_id") or "").strip().lower() not in excluded_set
    ]

    det_ids = _dedupe_entities(
        [
            *[str(item.get("entity_id") or "") for item in door_sensors],
            *[str(item.get("entity_id") or "") for item in power_sensors],
            *manual_deterministic,
        ],
        excluded_set,
    )
    csi_ids = _dedupe_entities(
        [
            *[str(item.get("entity_id") or "") for item in csi_entries],
            *manual_csi,
        ],
        excluded_set,
    )

    entity_areas: dict[str, str] = {}
    raw_areas = disc.get("entity_areas")
    if isinstance(raw_areas, Mapping):
        for eid, area_id in raw_areas.items():
            eid_str = str(eid or "").strip()
            area_str = str(area_id or "").strip()
            if eid_str and area_str and eid_str.lower() not in excluded_set:
                entity_areas[eid_str] = area_str

    entity_floors: dict[str, str | None] = {}
    raw_entity_floors = disc.get("entity_floors")
    if isinstance(raw_entity_floors, Mapping):
        for eid, raw_floor in raw_entity_floors.items():
            eid_str = str(eid or "").strip()
            if not eid_str or eid_str.lower() in excluded_set:
                continue
            floor_str = str(raw_floor).strip() if raw_floor else None
            entity_floors[eid_str] = floor_str

    area_floors: dict[str, str | None] = {}
    raw_area_floors = disc.get("area_floors")
    if isinstance(raw_area_floors, Mapping):
        for aid, raw_floor in raw_area_floors.items():
            aid_str = str(aid or "").strip()
            if aid_str:
                area_floors[aid_str] = str(raw_floor).strip() if raw_floor else None

    nodes_by_id: dict[str, dict[str, Any]] = {}
    for node in disc.get("nodes", []) if isinstance(disc.get("nodes"), list) else []:
        if not isinstance(node, Mapping):
            continue
        nid = str(node.get("id") or node.get("entity_id") or "").strip()
        if not nid or nid.lower() in excluded_set:
            continue
        raw_floor = node.get("floor_id")
        nodes_by_id[nid] = {
            **dict(node),
            "id": nid,
            "entity_id": str(node.get("entity_id") or nid).strip(),
            "floor_id": str(raw_floor).strip() if raw_floor else None,
        }

    for eid in det_ids:
        if eid.startswith("binary_sensor.") or eid in nodes_by_id:
            continue
        nodes_by_id[eid] = {
            "id": eid,
            "entity_id": eid,
            "area_id": entity_areas.get(eid),
            "floor_id": entity_floors.get(eid),
            "kind": "plug",
        }
        entity_floors.setdefault(eid, None)

    for eid in csi_ids:
        if eid in nodes_by_id:
            continue
        nodes_by_id[eid] = {
            "id": eid,
            "entity_id": eid,
            "area_id": entity_areas.get(eid),
            "floor_id": entity_floors.get(eid),
            "kind": "csi",
        }
        entity_floors.setdefault(eid, None)

    return {
        "floors": floors,
        "rooms": sorted(rooms_by_id.values(), key=lambda r: r["area_id"]),
        "nodes": sorted(nodes_by_id.values(), key=lambda n: n["id"]),
        "deterministic_entities": det_ids,
        "csi_sensors": csi_ids,
        "entity_areas": entity_areas,
        "entity_floors": entity_floors,
        "area_floors": area_floors,
        "door_sensors": door_sensors,
        "power_sensors": power_sensors,
    }
