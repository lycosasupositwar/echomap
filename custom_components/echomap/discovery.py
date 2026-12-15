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


def _extract_areas(area_reg: Any) -> list[dict[str, str]]:
    if area_reg is None:
        return []
    entries: Iterable[Any] = ()
    async_list = getattr(area_reg, "async_list_areas", None)
    if callable(async_list):
        try:
            entries = async_list() or ()
        except Exception:
            entries = ()
    elif isinstance(getattr(area_reg, "areas", None), Mapping):
        entries = area_reg.areas.values()

    rooms: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for area in entries:
        area_id = str(getattr(area, "id", "") or "").strip()
        if not area_id or area_id in seen_ids:
            continue
        seen_ids.add(area_id)
        name = str(getattr(area, "name", "") or area_id).strip() or area_id
        rooms.append({"area_id": area_id, "name": name})
    rooms.sort(key=lambda item: item["area_id"])
    return rooms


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
    """Discover HA rooms, Wi-Fi CSI/FTM sensors, doors/windows, and power plugs."""
    excluded_set = _normalize_excluded(excluded_entities)
    area_reg = _safe_registry_get(ar, hass)
    device_reg = _safe_registry_get(dr, hass)
    entity_reg = _safe_registry_get(er, hass)

    rooms = _extract_areas(area_reg)
    rooms_by_id: dict[str, dict[str, str]] = {r["area_id"]: r for r in rooms}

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

            raw_area = (
                getattr(entry, "area_id", None)
                or _resolve_device_area(device_reg, getattr(entry, "device_id", None))
                or attrs_map.get("area_id")
            )
            area_id = str(raw_area).strip() if raw_area else None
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
                raw_dc = attrs_map.get("device_class")
                device_class = str(raw_dc).strip().lower() if raw_dc else ""
                raw_uid = attrs_map.get("unique_id")
                unique_id = str(raw_uid).strip() if raw_uid else None
                candidates.append(
                    {
                        "entity_id": entity_id,
                        "area_id": area_id,
                        "device_class": device_class,
                        "platform": platform,
                        "unique_id": unique_id,
                        "attributes": attrs_map,
                    }
                )
                if area_reg is None and area_id and area_id not in rooms_by_id:
                    rooms_by_id[area_id] = {"area_id": area_id, "name": area_id}

    csi_sensors: list[dict[str, Any]] = []
    door_sensors: list[dict[str, Any]] = []
    power_sensors: list[dict[str, Any]] = []
    entity_areas: dict[str, str] = {}

    for item in candidates:
        entity_id = item["entity_id"]
        if entity_id.lower() in excluded_set:
            continue
        area_id = item["area_id"]
        device_class = item["device_class"]
        platform = item["platform"]
        unique_id = item["unique_id"]
        attrs_map = item["attributes"]

        if entity_id.startswith("binary_sensor.") and device_class in DOOR_DEVICE_CLASSES:
            door_sensors.append(
                {
                    "entity_id": entity_id,
                    "area_id": area_id,
                    "device_class": device_class,
                }
            )
            if area_id:
                entity_areas[entity_id] = area_id
            continue

        if entity_id.startswith("sensor.") and device_class == "power":
            power_sensors.append({"entity_id": entity_id, "area_id": area_id})
            if area_id:
                entity_areas[entity_id] = area_id
            continue

        if entity_id.startswith("sensor.") and (
            platform == "esphome"
            or _matches_csi_keywords(entity_id, unique_id, attrs_map)
        ):
            csi_sensors.append({"entity_id": entity_id, "area_id": area_id})
            if area_id:
                entity_areas[entity_id] = area_id

    sorted_rooms = sorted(rooms_by_id.values(), key=lambda r: r["area_id"])
    csi_sensors.sort(key=lambda r: r["entity_id"])
    door_sensors.sort(key=lambda r: r["entity_id"])
    power_sensors.sort(key=lambda r: r["entity_id"])

    return {
        "rooms": sorted_rooms,
        "csi_sensors": csi_sensors,
        "door_sensors": door_sensors,
        "power_sensors": power_sensors,
        "entity_areas": entity_areas,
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

    rooms_by_id: dict[str, dict[str, str]] = {}
    for room in disc.get("rooms", []) if isinstance(disc.get("rooms"), list) else []:
        if not isinstance(room, Mapping):
            continue
        area_id = str(room.get("area_id") or "").strip()
        if not area_id:
            continue
        name = str(room.get("name") or area_id).strip() or area_id
        rooms_by_id[area_id] = {"area_id": area_id, "name": name}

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

    return {
        "rooms": sorted(rooms_by_id.values(), key=lambda r: r["area_id"]),
        "deterministic_entities": det_ids,
        "csi_sensors": csi_ids,
        "entity_areas": entity_areas,
        "door_sensors": door_sensors,
        "power_sensors": power_sensors,
    }
