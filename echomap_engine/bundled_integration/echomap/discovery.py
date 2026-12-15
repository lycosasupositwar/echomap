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

DOOR_DEVICE_CLASSES = frozenset({"door", "opening", "window", "garage_door"})
ENTRY_DOOR_DEFAULT_DEVICE_CLASSES = frozenset({"door", "garage_door"})
CSI_KEYWORDS = (
    "csi",
    "ftm",
    "respiration",
    "echomap",
    "csi_variance",
    "ftm_distance",
    "rtt",
)
EXCLUDED_ENTITY_CATEGORIES = frozenset({"diagnostic", "config"})
EXCLUDED_CSI_DEVICE_CLASSES = frozenset(
    {
        "temperature",
        "humidity",
        "signal_strength",
        "illuminance",
        "battery",
        "voltage",
        "current",
        "energy",
        "timestamp",
        "duration",
        "enum",
        "frequency",
        "pressure",
    }
)
EXCLUDED_SYSTEM_KEYWORDS = (
    "nspanel",
    "ns_panel",
    "blueprint",
    "nextion",
    "tft",
    "display",
    "brightness",
    "screensaver",
    "notification",
    "current_page",
    "charset",
    "version",
    "rssi",
    "uptime",
    "wifi_signal",
    "free_heap",
    "bluetooth",
    "zigbee2mqtt_bridge",
    "zigbee2mqtt bridge",
    "permit_join",
    "z2m_bridge",
    "z2m bridge",
)
EXCLUDED_SWITCH_PLUG_KEYWORDS = (
    "scale_protection",
    "child_lock",
    "window_detection",
    "open_window",
    "boost",
    "trigger",
    "radiateur",
    "radiator",
    "thermostat",
    "trv",
    "valve",
    "indicator",
    "backlight",
    "led_enable",
)
EXCLUDED_DOOR_KEYWORDS = (
    "nspanel",
    "blueprint",
    "nextion",
    "tft",
    "display",
    "battery_low",
    "tamper",
    "button",
    "microphone",
    "connectivity",
)
POWER_UNITS = frozenset({"w", "kw"})
PLUG_SENSOR_DEVICE_CLASSES = frozenset({"power", "current", "energy"})
_PLUG_PLATFORMS = frozenset({"zha", "zigbee2mqtt", "mqtt"})
_PLUG_SUFFIXES = (
    "_active_power",
    "_apparent_power",
    "_reactive_power",
    "_power",
    "_current",
    "_energy",
    "_voltage",
    "_switch",
    "_outlet",
)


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


def _resolve_device(device_reg: Any, device_id: str | None) -> Any | None:
    if device_reg is None or not device_id:
        return None
    async_get = getattr(device_reg, "async_get", None)
    if callable(async_get):
        try:
            return async_get(device_id)
        except Exception:
            return None
    devices = getattr(device_reg, "devices", None)
    if isinstance(devices, Mapping):
        return devices.get(device_id)
    return None


def _resolve_device_area(device_reg: Any, device_id: str | None) -> str | None:
    device = _resolve_device(device_reg, device_id)
    if device is None:
        return None
    raw_area = getattr(device, "area_id", None)
    return str(raw_area).strip() if raw_area else None


def _resolve_device_floor(device_reg: Any, device_id: str | None) -> str | None:
    device = _resolve_device(device_reg, device_id)
    if device is None:
        return None
    raw_floor = getattr(device, "floor_id", None)
    return str(raw_floor).strip() if raw_floor else None


def _resolve_device_name(device_reg: Any, device_id: str | None) -> str | None:
    device = _resolve_device(device_reg, device_id)
    if device is None:
        return None
    raw_name = getattr(device, "name_by_user", None) or getattr(device, "name", None)
    cleaned = str(raw_name).strip() if raw_name is not None else ""
    return cleaned or None


def _clean_plug_entity_name(entity_id: str) -> str:
    raw = str(entity_id or "").strip()
    object_id = raw.split(".", 1)[1] if "." in raw else raw
    lower_obj = object_id.lower()
    for suffix in _PLUG_SUFFIXES:
        if lower_obj.endswith(suffix) and len(object_id) > len(suffix):
            return object_id[: len(object_id) - len(suffix)]
    return object_id


def _resolve_plug_node_id(
    device_reg: Any,
    device_id: str | None,
    entity_id: str,
) -> str:
    device_name = _resolve_device_name(device_reg, device_id)
    if device_name:
        return device_name
    return _clean_plug_entity_name(entity_id)


def _iter_zigbee_nodes(
    zigbee_nodes: Iterable[Any] | Mapping[str, Any] | None,
) -> Iterable[Any]:
    if zigbee_nodes is None:
        return ()
    if isinstance(zigbee_nodes, Mapping):
        return zigbee_nodes.values()
    return zigbee_nodes


def deduplicate_nodes_with_zigbee(
    nodes: Iterable[Mapping[str, Any]],
    zigbee_nodes: Iterable[Any] | Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Merge discovered nodes with Zigbee2MQTT/ZHA nodes using case-insensitive name matching."""
    merged_list: list[dict[str, Any]] = []
    index_by_key: dict[str, int] = {}

    for raw_node in nodes:
        if not isinstance(raw_node, Mapping):
            continue
        node = dict(raw_node)
        nid = str(node.get("id") or node.get("name") or node.get("entity_id") or "").strip()
        if not nid:
            continue
        node["id"] = nid
        if not node.get("name"):
            node["name"] = nid
        idx = len(merged_list)
        merged_list.append(node)
        index_by_key.setdefault(nid.lower(), idx)
        name_str = str(node.get("name") or "").strip()
        if name_str:
            index_by_key.setdefault(name_str.lower(), idx)

    for zb in _iter_zigbee_nodes(zigbee_nodes):
        if isinstance(zb, Mapping):
            friendly_raw = (
                zb.get("friendly_name")
                or zb.get("friendlyName")
                or zb.get("name")
                or zb.get("id")
                or zb.get("ieee")
            )
            ieee_raw = zb.get("ieee") or zb.get("ieeeAddr")
            source_raw = zb.get("source")
        else:
            friendly_raw = (
                getattr(zb, "friendly_name", None)
                or getattr(zb, "name", None)
                or getattr(zb, "id", None)
                or getattr(zb, "ieee", None)
            )
            ieee_raw = getattr(zb, "ieee", None)
            source_raw = getattr(zb, "source", None)

        friendly_name = str(friendly_raw or "").strip()
        if not friendly_name:
            continue
        ieee = str(ieee_raw or "").strip() or None
        source = str(source_raw or "zigbee2mqtt").strip() or "zigbee2mqtt"

        key = friendly_name.lower()
        existing_idx = index_by_key.get(key)
        if existing_idx is not None:
            existing = merged_list[existing_idx]
            if ieee and not existing.get("ieee"):
                existing["ieee"] = ieee
            continue

        idx = len(merged_list)
        merged_list.append(
            {
                "id": friendly_name,
                "name": friendly_name,
                "ieee": ieee,
                "area_id": None,
                "floor_id": None,
                "kind": "plug",
                "source": source,
            }
        )
        index_by_key[key] = idx

    merged_list.sort(key=lambda n: str(n["id"]).lower())
    return merged_list


def _get_live_state(hass: Any, entity_id: str) -> Any | None:
    states = getattr(hass, "states", None)
    get_fn = getattr(states, "get", None)
    if callable(get_fn):
        try:
            return get_fn(entity_id)
        except Exception:
            return None
    return None


def _normalize_entity_category(raw_cat: Any) -> str:
    if raw_cat is None:
        return ""
    val = getattr(raw_cat, "value", raw_cat)
    return str(val or "").strip().lower()


def _contains_any_keyword(
    parts: Iterable[str | None], keywords: Iterable[str]
) -> bool:
    haystack = " ".join(str(p).strip().lower() for p in parts if p)
    if not haystack:
        return False
    return any(kw in haystack for kw in keywords)


def _is_valid_csi_sensor(item: Mapping[str, Any]) -> bool:
    entity_id = str(item.get("entity_id") or "")
    if not entity_id.startswith("sensor."):
        return False
    if str(item.get("entity_category") or "") in EXCLUDED_ENTITY_CATEGORIES:
        return False
    if str(item.get("device_class") or "") in EXCLUDED_CSI_DEVICE_CLASSES:
        return False
    if str(item.get("unit_of_measurement") or "").strip().lower() in {"°c", "°f"}:
        return False
    if _contains_any_keyword(
        (
            entity_id,
            item.get("unique_id"),
            item.get("original_name"),
            item.get("device_name"),
        ),
        EXCLUDED_SYSTEM_KEYWORDS,
    ):
        return False
    return _contains_any_keyword(
        (entity_id, item.get("unique_id"), item.get("original_name")),
        CSI_KEYWORDS,
    )


def _is_valid_power_sensor(item: Mapping[str, Any]) -> bool:
    entity_id = str(item.get("entity_id") or "")
    if not entity_id.startswith("sensor."):
        return False
    if str(item.get("entity_category") or "") in EXCLUDED_ENTITY_CATEGORIES:
        return False
    if _contains_any_keyword(
        (
            entity_id,
            item.get("unique_id"),
            item.get("original_name"),
            item.get("device_name"),
        ),
        EXCLUDED_SYSTEM_KEYWORDS,
    ):
        return False
    dc = str(item.get("device_class") or "")
    if dc == "power":
        return True
    unit = str(item.get("unit_of_measurement") or "")
    return dc == "" and unit in POWER_UNITS


def _is_valid_door_sensor(item: Mapping[str, Any]) -> bool:
    entity_id = str(item.get("entity_id") or "")
    if not entity_id.startswith("binary_sensor."):
        return False
    if str(item.get("device_class") or "") not in DOOR_DEVICE_CLASSES:
        return False
    if str(item.get("entity_category") or "") in EXCLUDED_ENTITY_CATEGORIES:
        return False
    return not _contains_any_keyword(
        (
            entity_id,
            item.get("unique_id"),
            item.get("original_name"),
            item.get("device_name"),
        ),
        EXCLUDED_DOOR_KEYWORDS,
    )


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
            device_name = _resolve_device_name(device_reg, device_id)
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
            entity_category = _normalize_entity_category(
                getattr(entry, "entity_category", None)
                or attrs_map.get("entity_category")
            )
            original_name = str(
                getattr(entry, "original_name", None)
                or getattr(entry, "name", None)
                or attrs_map.get("friendly_name")
                or ""
            ).strip()
            unit_of_measurement = str(
                getattr(entry, "unit_of_measurement", None)
                or attrs_map.get("unit_of_measurement")
                or ""
            ).strip().lower()

            candidates.append(
                {
                    "entity_id": entity_id,
                    "device_id": str(device_id).strip() if device_id else None,
                    "device_name": device_name,
                    "area_id": area_id,
                    "floor_id": floor_id,
                    "device_class": device_class,
                    "platform": platform,
                    "unique_id": unique_id,
                    "entity_category": entity_category,
                    "original_name": original_name,
                    "unit_of_measurement": unit_of_measurement,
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
                entity_category = _normalize_entity_category(
                    attrs_map.get("entity_category")
                )
                original_name = str(attrs_map.get("friendly_name") or "").strip()
                unit_of_measurement = str(
                    attrs_map.get("unit_of_measurement") or ""
                ).strip().lower()
                candidates.append(
                    {
                        "entity_id": entity_id,
                        "device_id": None,
                        "device_name": None,
                        "area_id": area_id,
                        "floor_id": floor_id,
                        "device_class": device_class,
                        "platform": platform,
                        "unique_id": unique_id,
                        "entity_category": entity_category,
                        "original_name": original_name,
                        "unit_of_measurement": unit_of_measurement,
                        "attributes": attrs_map,
                    }
                )
                if area_reg is None and area_id and area_id not in rooms_by_id:
                    room_entry: dict[str, Any] = {"area_id": area_id, "name": area_id}
                    if floor_reg is not None or floor_id is not None:
                        room_entry["floor_id"] = floor_id
                    rooms_by_id[area_id] = room_entry

    plug_device_ids: set[str] = set()
    for item in candidates:
        eid = item["entity_id"]
        if eid.lower() in excluded_set:
            continue
        dc = item["device_class"]
        plat = item["platform"]
        did = item.get("device_id")
        is_valid_switch_plug = (
            eid.startswith("switch.")
            and plat in _PLUG_PLATFORMS
            and dc in {"outlet", "switch", ""}
            and item["entity_category"] not in EXCLUDED_ENTITY_CATEGORIES
            and not _contains_any_keyword(
                (eid, item.get("original_name"), item.get("device_name")),
                EXCLUDED_SYSTEM_KEYWORDS + EXCLUDED_SWITCH_PLUG_KEYWORDS,
            )
        )
        if did and (_is_valid_power_sensor(item) or is_valid_switch_plug):
            plug_device_ids.add(did)

    csi_sensors: list[dict[str, Any]] = []
    door_sensors: list[dict[str, Any]] = []
    power_sensors: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    seen_node_ids: set[str] = set()
    plug_groups: dict[str, dict[str, Any]] = {}
    plug_key_by_device: dict[str, str] = {}
    entity_areas: dict[str, str] = {}
    entity_floors: dict[str, str | None] = {}

    def _add_plug_entity(
        *,
        entity_id: str,
        device_id: str | None,
        device_name: str | None,
        area_id: str | None,
        floor_id: str | None,
        is_power: bool,
        is_switch: bool,
    ) -> None:
        if area_id:
            entity_areas[entity_id] = area_id
        entity_floors[entity_id] = floor_id

        resolved_name = device_name or _resolve_plug_node_id(device_reg, device_id, entity_id)
        group_key = (
            plug_key_by_device.get(device_id)
            if device_id and device_id in plug_key_by_device
            else resolved_name.lower()
        )
        if device_id:
            plug_key_by_device.setdefault(device_id, group_key)

        priority = 2 if is_power else (1 if is_switch else 0)
        group = plug_groups.get(group_key)
        if group is None:
            plug_groups[group_key] = {
                "id": resolved_name,
                "name": resolved_name,
                "entity_id": entity_id,
                "_priority": priority,
                "entity_ids": [entity_id],
                "area_id": area_id,
                "floor_id": floor_id,
                "kind": "plug",
            }
            return

        if entity_id not in group["entity_ids"]:
            group["entity_ids"].append(entity_id)
        if priority > group["_priority"]:
            group["entity_id"] = entity_id
            group["_priority"] = priority
        if not group.get("area_id") and area_id:
            group["area_id"] = area_id
        if group.get("floor_id") is None and floor_id is not None:
            group["floor_id"] = floor_id

    for item in candidates:
        entity_id = item["entity_id"]
        if entity_id.lower() in excluded_set:
            continue
        device_id = item.get("device_id")
        device_name = item.get("device_name")
        area_id = item["area_id"]
        floor_id = item["floor_id"]
        device_class = item["device_class"]
        platform = item["platform"]
        unique_id = item["unique_id"]
        attrs_map = item["attributes"]

        if _is_valid_door_sensor(item):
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

        if _is_valid_power_sensor(item):
            power_sensors.append(
                {"entity_id": entity_id, "area_id": area_id, "floor_id": floor_id}
            )
            _add_plug_entity(
                entity_id=entity_id,
                device_id=device_id,
                device_name=device_name,
                area_id=area_id,
                floor_id=floor_id,
                is_power=True,
                is_switch=False,
            )
            continue

        if (
            entity_id.startswith("sensor.")
            and device_class in {"current", "energy"}
            and device_id
            and device_id in plug_device_ids
            and item["entity_category"] not in EXCLUDED_ENTITY_CATEGORIES
            and not _contains_any_keyword(
                (entity_id, unique_id, item.get("original_name"), device_name),
                EXCLUDED_SYSTEM_KEYWORDS,
            )
        ):
            _add_plug_entity(
                entity_id=entity_id,
                device_id=device_id,
                device_name=device_name,
                area_id=area_id,
                floor_id=floor_id,
                is_power=False,
                is_switch=False,
            )
            continue

        if (
            entity_id.startswith("switch.")
            and platform in _PLUG_PLATFORMS
            and device_class in {"outlet", "switch", ""}
            and item["entity_category"] not in EXCLUDED_ENTITY_CATEGORIES
            and not _contains_any_keyword(
                (entity_id, unique_id, item.get("original_name"), device_name),
                EXCLUDED_SYSTEM_KEYWORDS + EXCLUDED_SWITCH_PLUG_KEYWORDS,
            )
        ):
            _add_plug_entity(
                entity_id=entity_id,
                device_id=device_id,
                device_name=device_name,
                area_id=area_id,
                floor_id=floor_id,
                is_power=False,
                is_switch=True,
            )
            continue

        if _is_valid_csi_sensor(item):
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

    for group in plug_groups.values():
        nid = group["id"]
        if nid.lower() in seen_node_ids:
            continue
        seen_node_ids.add(nid.lower())
        nodes.append(
            {
                "id": nid,
                "name": group["name"],
                "entity_id": group["entity_id"],
                "entity_ids": sorted(group["entity_ids"]),
                "area_id": group["area_id"],
                "floor_id": group["floor_id"],
                "kind": "plug",
            }
        )

    sorted_rooms = sorted(rooms_by_id.values(), key=lambda r: r["area_id"])
    csi_sensors.sort(key=lambda r: r["entity_id"])
    door_sensors.sort(key=lambda r: r["entity_id"])
    power_sensors.sort(key=lambda r: r["entity_id"])
    nodes.sort(key=lambda n: n["id"].lower())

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


def _is_echomap_tracker(entity_id: str, platform: str = "") -> bool:
    low = str(entity_id or "").strip().lower()
    if low.startswith("device_tracker.echomap_"):
        return True
    return str(platform or "").strip().lower() == DOMAIN


def _normalize_resident_state(raw_state: Any) -> str:
    text = str(raw_state or "").strip().lower()
    if not text or text == "unknown":
        return "unknown"
    if text == "unavailable":
        return "unavailable"
    if text == "home":
        return "home"
    if text == "not_home":
        return "not_home"
    # Zone name (e.g., "work", "office") means away from home.
    return "not_home"


def _iso_last_changed(state_obj: Any) -> str | None:
    lc = getattr(state_obj, "last_changed", None)
    if lc is None:
        return None
    iso_fn = getattr(lc, "isoformat", None)
    if callable(iso_fn):
        try:
            return str(iso_fn())
        except Exception:
            return None
    text = str(lc).strip()
    return text or None


def discover_known_people(
    hass: Any,
    *,
    tracked_people: Iterable[str] = (),
    excluded_entities: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Discover HA residents (person.* or unattached mobile device_tracker.*)."""
    excluded_set = _normalize_excluded(excluded_entities)
    states = getattr(hass, "states", None)
    get_state = getattr(states, "get", None)
    async_all = getattr(states, "async_all", None)

    entity_reg = _safe_registry_get(er, hass)
    platform_by_eid: dict[str, str] = {}
    if entity_reg is not None:
        for entry in _iter_entity_registry_entries(entity_reg):
            eid = str(getattr(entry, "entity_id", "") or "").strip().lower()
            if eid:
                platform_by_eid[eid] = str(
                    getattr(entry, "platform", "") or ""
                ).strip().lower()

    def _build_person_dict(eid: str, state_obj: Any) -> dict[str, Any]:
        attrs = getattr(state_obj, "attributes", None) if state_obj is not None else None
        attrs_map: Mapping[str, Any] = attrs if isinstance(attrs, Mapping) else {}
        friendly = str(attrs_map.get("friendly_name") or "").strip()
        if not friendly:
            obj_id = eid.split(".", 1)[1] if "." in eid else eid
            friendly = obj_id.replace("_", " ").strip().title() or eid
        raw_trackers = attrs_map.get("device_trackers")
        trackers = [
            str(t).strip()
            for t in (raw_trackers if isinstance(raw_trackers, (list, tuple)) else ())
            if str(t).strip() and not _is_echomap_tracker(str(t))
        ]
        if eid.lower().startswith("device_tracker.") and not trackers:
            trackers = [eid]
        raw_state = getattr(state_obj, "state", None) if state_obj is not None else None
        return {
            "id": eid,
            "entity_id": eid,
            "name": friendly,
            "state": _normalize_resident_state(raw_state),
            "trackers": trackers,
            "last_changed": _iso_last_changed(state_obj),
        }

    explicit = _dedupe_entities(tracked_people, excluded_set)
    if explicit:
        results: list[dict[str, Any]] = []
        for eid in explicit:
            low = eid.lower()
            plat = platform_by_eid.get(low, "")
            if _is_echomap_tracker(eid, plat):
                continue
            st_obj = get_state(eid) if callable(get_state) else None
            results.append(_build_person_dict(eid, st_obj))
        return results

    if not callable(async_all):
        return []
    try:
        all_states = list(async_all() or ())
    except Exception:
        all_states = []

    people: list[dict[str, Any]] = []
    claimed_trackers: set[str] = set()
    tracker_states: list[Any] = []

    for st_obj in all_states:
        eid = str(getattr(st_obj, "entity_id", "") or "").strip()
        if not eid:
            continue
        low = eid.lower()
        if low in excluded_set:
            continue
        attrs = getattr(st_obj, "attributes", None)
        attrs_map: Mapping[str, Any] = attrs if isinstance(attrs, Mapping) else {}
        plat = platform_by_eid.get(low) or str(attrs_map.get("platform") or "").strip().lower()
        if _is_echomap_tracker(eid, plat):
            continue

        if low.startswith("person."):
            raw_trackers = attrs_map.get("device_trackers")
            valid_trackers = [
                str(t).strip()
                for t in (raw_trackers if isinstance(raw_trackers, (list, tuple)) else ())
                if str(t).strip()
                and not _is_echomap_tracker(
                    str(t), platform_by_eid.get(str(t).strip().lower(), "")
                )
            ]
            # Ignore technical person.* accounts that have no tracker associated.
            if not valid_trackers:
                continue
            for t in valid_trackers:
                claimed_trackers.add(t.lower())
            people.append(_build_person_dict(eid, st_obj))
        elif low.startswith("device_tracker."):
            tracker_states.append((eid, st_obj, attrs_map, plat))

    # Fallback on unattached mobile device_tracker.* entities.
    for eid, st_obj, attrs_map, plat in tracker_states:
        if eid.lower() in claimed_trackers:
            continue
        source_type = str(attrs_map.get("source_type") or "").strip().lower()
        is_mobile = source_type in {"gps", "bluetooth", "bluetooth_le"} or plat == "mobile_app"
        if not is_mobile:
            continue
        people.append(_build_person_dict(eid, st_obj))

    people.sort(key=lambda item: item["entity_id"].lower())
    return people


def merge_discovery_with_options(
    discovered: Mapping[str, Any] | None,
    *,
    auto_discover: bool = True,
    excluded_entities: Iterable[str] | None = None,
    manual_rooms: Iterable[str] = (),
    manual_deterministic: Iterable[str] = (),
    manual_csi: Iterable[str] = (),
    entry_door_sensors: Iterable[str] = (),
    tracked_people: Iterable[str] = (),
    known_people: Iterable[Mapping[str, Any]] | None = None,
    zigbee_nodes: Iterable[Any] | Mapping[str, Any] | None = None,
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
    explicit_entry_doors = _dedupe_entities(entry_door_sensors, excluded_set)
    explicit_entry_set = {eid.lower() for eid in explicit_entry_doors}
    door_by_lower = {
        str(item.get("entity_id") or "").strip().lower(): item for item in door_sensors
    }

    if explicit_entry_doors:
        resolved_entry_doors = list(explicit_entry_doors)
        for eid in explicit_entry_doors:
            if eid.lower() not in door_by_lower:
                new_door = {
                    "entity_id": eid,
                    "area_id": None,
                    "floor_id": None,
                    "device_class": "door",
                    "is_entry_door": True,
                }
                door_sensors.append(new_door)
                door_by_lower[eid.lower()] = new_door
        for item in door_sensors:
            eid_low = str(item.get("entity_id") or "").strip().lower()
            item["is_entry_door"] = eid_low in explicit_entry_set
    else:
        resolved_entry_doors = []
        for item in door_sensors:
            dc = str(item.get("device_class") or "").strip().lower()
            is_entry = dc in ENTRY_DOOR_DEFAULT_DEVICE_CLASSES
            item["is_entry_door"] = is_entry
            if is_entry and item.get("entity_id"):
                resolved_entry_doors.append(str(item["entity_id"]))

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
            *resolved_entry_doors,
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

    nodes_by_key: dict[str, dict[str, Any]] = {}
    covered_entity_ids: set[str] = set()
    for node in disc.get("nodes", []) if isinstance(disc.get("nodes"), list) else []:
        if not isinstance(node, Mapping):
            continue
        nid = str(node.get("id") or node.get("entity_id") or "").strip()
        if not nid or nid.lower() in excluded_set:
            continue
        raw_entity_ids = node.get("entity_ids")
        if isinstance(raw_entity_ids, list) and raw_entity_ids:
            filtered_eids = [
                str(e).strip()
                for e in raw_entity_ids
                if str(e).strip() and str(e).strip().lower() not in excluded_set
            ]
            if not filtered_eids:
                continue
        else:
            filtered_eids = []

        primary_eid = str(node.get("entity_id") or (filtered_eids[0] if filtered_eids else nid)).strip()
        if primary_eid.lower() in excluded_set:
            if filtered_eids:
                primary_eid = filtered_eids[0]
            else:
                continue

        raw_floor = node.get("floor_id")
        node_entry = {
            **dict(node),
            "id": nid,
            "name": str(node.get("name") or nid).strip() or nid,
            "entity_id": primary_eid,
            "floor_id": str(raw_floor).strip() if raw_floor else None,
        }
        if filtered_eids:
            node_entry["entity_ids"] = filtered_eids

        nodes_by_key[nid.lower()] = node_entry
        covered_entity_ids.add(primary_eid.lower())
        for sub_eid in filtered_eids:
            covered_entity_ids.add(sub_eid.lower())

    for eid in det_ids:
        low_eid = eid.lower()
        if eid.startswith("binary_sensor.") or low_eid in covered_entity_ids or low_eid in nodes_by_key:
            continue
        cleaned_name = _clean_plug_entity_name(eid) if "." in eid else eid
        if cleaned_name.lower() in nodes_by_key:
            covered_entity_ids.add(low_eid)
            continue
        nodes_by_key[cleaned_name.lower()] = {
            "id": cleaned_name,
            "name": cleaned_name,
            "entity_id": eid,
            "entity_ids": [eid],
            "area_id": entity_areas.get(eid),
            "floor_id": entity_floors.get(eid),
            "kind": "plug",
        }
        covered_entity_ids.add(low_eid)
        entity_floors.setdefault(eid, None)

    for eid in csi_ids:
        low_eid = eid.lower()
        if low_eid in covered_entity_ids or low_eid in nodes_by_key:
            continue
        nodes_by_key[low_eid] = {
            "id": eid,
            "name": eid,
            "entity_id": eid,
            "area_id": entity_areas.get(eid),
            "floor_id": entity_floors.get(eid),
            "kind": "csi",
        }
        covered_entity_ids.add(low_eid)
        entity_floors.setdefault(eid, None)

    final_nodes = (
        deduplicate_nodes_with_zigbee(nodes_by_key.values(), zigbee_nodes)
        if zigbee_nodes is not None
        else sorted(nodes_by_key.values(), key=lambda n: str(n["id"]).lower())
    )

    return {
        "floors": floors,
        "rooms": sorted(rooms_by_id.values(), key=lambda r: r["area_id"]),
        "nodes": final_nodes,
        "deterministic_entities": det_ids,
        "csi_sensors": csi_ids,
        "entry_door_sensors": sorted(set(resolved_entry_doors)),
        "known_people": [dict(p) for p in (known_people or ()) if isinstance(p, Mapping)],
        "entity_areas": entity_areas,
        "entity_floors": entity_floors,
        "area_floors": area_floors,
        "door_sensors": door_sensors,
        "power_sensors": power_sensors,
    }
