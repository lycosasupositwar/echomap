"""Diagnostic sensor platform for EchoMap."""

from __future__ import annotations

from typing import Any, Callable, Mapping

try:
    from homeassistant.components.sensor import SensorEntity, SensorStateClass
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.const import EntityCategory
    from homeassistant.core import HomeAssistant, callback
    from homeassistant.helpers.device_registry import DeviceInfo
    from homeassistant.helpers.entity_platform import AddEntitiesCallback
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    ConfigEntry = Any  # type: ignore[misc,assignment]
    HomeAssistant = Any  # type: ignore[misc,assignment]
    DeviceInfo = dict  # type: ignore[misc,assignment]
    AddEntitiesCallback = Callable[[list[Any]], None]  # type: ignore[misc,assignment]

    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    class SensorStateClass:  # type: ignore[no-redef]
        """Fallback SensorStateClass values."""

        MEASUREMENT = "measurement"

    class EntityCategory:  # type: ignore[no-redef]
        """Fallback EntityCategory values."""

        DIAGNOSTIC = "diagnostic"

    class SensorEntity:  # type: ignore[no-redef]
        """Fallback SensorEntity for environments without Home Assistant."""

        hass: Any = None

        def async_write_ha_state(self) -> None:
            return None

from .const import DATA_ENTRIES, DATA_HUB, DOMAIN


def _resolve_hub_and_unsubs(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[Any, list[Callable[[], None]] | None]:
    domain_data = hass.data.get(DOMAIN, {})
    entries_store = domain_data.get(DATA_ENTRIES, {})
    entry_record = entries_store.get(getattr(entry, "entry_id", None))
    if isinstance(entry_record, dict):
        return entry_record.get("hub"), entry_record.get("unsubs")
    return domain_data.get(DATA_HUB), None


def _get_discovered_nodes(hub: Any) -> list[dict[str, Any]]:
    ctx = getattr(hub, "discovered_context", None)
    if not isinstance(ctx, Mapping):
        return []
    raw_nodes = ctx.get("nodes", [])
    if not isinstance(raw_nodes, list):
        return []
    return [dict(n) for n in raw_nodes if isinstance(n, Mapping)]


def _get_discovered_doors(hub: Any) -> list[str]:
    ctx = getattr(hub, "discovered_context", None)
    if not isinstance(ctx, Mapping):
        return []
    raw_doors = ctx.get("door_sensors", [])
    if not isinstance(raw_doors, list):
        return []
    return sorted(
        {
            str(d.get("entity_id")).strip()
            for d in raw_doors
            if isinstance(d, Mapping) and str(d.get("entity_id") or "").strip()
        }
    )


def _get_unassigned_node_names(hub: Any) -> list[str]:
    snapshot = getattr(hub, "latest_snapshot", None)
    if isinstance(snapshot, Mapping) and isinstance(snapshot.get("unassigned_nodes"), list):
        return sorted(
            {
                str(nid).strip()
                for nid in snapshot["unassigned_nodes"]
                if str(nid or "").strip()
            }
        )

    overrides = getattr(hub, "layout_overrides", None)
    nfo = (
        overrides.get("node_floor_overrides", {})
        if isinstance(overrides, Mapping) and isinstance(overrides.get("node_floor_overrides"), Mapping)
        else {}
    )
    unassigned: list[str] = []
    for node in _get_discovered_nodes(hub):
        nid = str(node.get("id") or node.get("name") or node.get("entity_id") or "").strip()
        if not nid:
            continue
        floor_id = nfo.get(nid) if nid in nfo else node.get("floor_id")
        if not floor_id:
            unassigned.append(str(node.get("name") or nid))
    return sorted(set(unassigned))


def _get_detections_by_sensor(hub: Any) -> dict[str, list[str]]:
    snapshot = getattr(hub, "latest_snapshot", None)
    if not isinstance(snapshot, Mapping):
        return {}
    targets = snapshot.get("targets")
    if not isinstance(targets, list):
        return {}
    detections: dict[str, set[str]] = {}
    for target in targets:
        if not isinstance(target, Mapping):
            continue
        target_id = str(target.get("id") or "").strip()
        if not target_id:
            continue
        sensor_ids: set[str] = set()
        raw_detected = target.get("detected_by")
        if isinstance(raw_detected, (list, tuple)):
            for raw_sid in raw_detected:
                sid = str(raw_sid or "").strip()
                if sid:
                    sensor_ids.add(sid)
        raw_primary = target.get("primary_sensor")
        primary_sid = str(raw_primary or "").strip()
        if primary_sid:
            sensor_ids.add(primary_sid)
        for sid in sensor_ids:
            detections.setdefault(sid, set()).add(target_id)
    return {sid: sorted(tids) for sid, tids in sorted(detections.items())}


class _EchoMapDiagnosticSensorBase(SensorEntity):
    """Shared base for EchoMap diagnostic sensor entities."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry_id: str, hub: Any) -> None:
        self._entry_id = entry_id
        self._hub = hub

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name="EchoMap",
            manufacturer="EchoMap",
        )

    @property
    def entity_category(self) -> str:
        return EntityCategory.DIAGNOSTIC

    @property
    def should_poll(self) -> bool:
        return False

    def refresh_state(self) -> None:
        """Push updated state to Home Assistant if entity is registered."""
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()


class EchoMapNodesCountSensor(_EchoMapDiagnosticSensorBase):
    """Diagnostic sensor reporting the number of discovered radio/plug nodes."""

    _attr_translation_key = "echomap_nodes_count"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_echomap_nodes_count"

    @property
    def icon(self) -> str:
        return "mdi:access-point-network"

    @property
    def state_class(self) -> str:
        return SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int:
        return len(_get_discovered_nodes(self._hub))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        names = sorted(
            {
                str(n.get("name") or n.get("id") or n.get("entity_id") or "").strip()
                for n in _get_discovered_nodes(self._hub)
                if str(n.get("name") or n.get("id") or n.get("entity_id") or "").strip()
            }
        )
        return {
            "nodes": names,
            "detections_by_sensor": _get_detections_by_sensor(self._hub),
        }


class EchoMapDoorsCountSensor(_EchoMapDiagnosticSensorBase):
    """Diagnostic sensor reporting the number of discovered door/window sensors."""

    _attr_translation_key = "echomap_doors_count"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_echomap_doors_count"

    @property
    def icon(self) -> str:
        return "mdi:door"

    @property
    def state_class(self) -> str:
        return SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int:
        return len(_get_discovered_doors(self._hub))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        ctx = getattr(self._hub, "discovered_context", None)
        snapshot = getattr(self._hub, "latest_snapshot", None)
        if isinstance(ctx, Mapping) and isinstance(ctx.get("entry_door_sensors"), list):
            entry_doors = list(ctx["entry_door_sensors"])
        elif isinstance(snapshot, Mapping) and isinstance(
            snapshot.get("entry_door_sensors"), list
        ):
            entry_doors = list(snapshot["entry_door_sensors"])
        else:
            entry_doors = []
        return {
            "doors": _get_discovered_doors(self._hub),
            "entry_door_sensors": entry_doors,
        }


class EchoMapUnassignedNodesCountSensor(_EchoMapDiagnosticSensorBase):
    """Diagnostic sensor reporting the number of nodes without an assigned floor."""

    _attr_translation_key = "echomap_unassigned_nodes_count"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_echomap_unassigned_nodes_count"

    @property
    def icon(self) -> str:
        return "mdi:map-marker-question"

    @property
    def state_class(self) -> str:
        return SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int:
        return len(_get_unassigned_node_names(self._hub))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"unassigned_nodes": _get_unassigned_node_names(self._hub)}


class EchoMapEngineModeSensor(_EchoMapDiagnosticSensorBase):
    """Diagnostic sensor reporting the active EchoMap engine mode."""

    _attr_translation_key = "echomap_engine_mode"

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_echomap_engine_mode"

    @property
    def icon(self) -> str:
        return "mdi:radar"

    @property
    def native_value(self) -> str:
        return str(getattr(self._hub, "engine_mode", "offline"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = getattr(self._hub, "latest_snapshot", None)
        ctx = getattr(self._hub, "discovered_context", None)

        raw_people = (
            snapshot.get("known_people")
            if isinstance(snapshot, Mapping) and isinstance(snapshot.get("known_people"), list)
            else (
                ctx.get("known_people")
                if isinstance(ctx, Mapping) and isinstance(ctx.get("known_people"), list)
                else []
            )
        )
        residents_home = [
            str(p.get("name") or p.get("entity_id") or "").strip()
            for p in raw_people
            if isinstance(p, Mapping) and str(p.get("state") or "").strip().lower() == "home"
        ]

        entry_doors = (
            list(snapshot.get("entry_door_sensors", []))
            if isinstance(snapshot, Mapping)
            and isinstance(snapshot.get("entry_door_sensors"), list)
            else (
                list(ctx.get("entry_door_sensors", []))
                if isinstance(ctx, Mapping)
                and isinstance(ctx.get("entry_door_sensors"), list)
                else []
            )
        )

        house_status = (
            str(snapshot.get("house_occupancy_status") or "unknown")
            if isinstance(snapshot, Mapping)
            else "unknown"
        )

        return {
            "engine_url": getattr(self._hub, "engine_url", None),
            "connected": bool(getattr(self._hub, "engine_connected", False)),
            "residents_home": [r for r in residents_home if r],
            "entry_door_sensors": entry_doors,
            "house_occupancy_status": house_status,
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EchoMap diagnostic sensor entities for a ConfigEntry."""
    hub, unsubs = _resolve_hub_and_unsubs(hass, entry)
    if hub is None:
        return

    entities: list[_EchoMapDiagnosticSensorBase] = [
        EchoMapNodesCountSensor(entry.entry_id, hub),
        EchoMapDoorsCountSensor(entry.entry_id, hub),
        EchoMapUnassignedNodesCountSensor(entry.entry_id, hub),
        EchoMapEngineModeSensor(entry.entry_id, hub),
    ]
    async_add_entities(entities)

    add_state_listener = getattr(hub, "add_state_listener", None)
    if callable(add_state_listener):
        @callback
        def _on_hub_state() -> None:
            for entity in entities:
                entity.refresh_state()

        unsub = add_state_listener(_on_hub_state)
        if isinstance(unsubs, list):
            unsubs.append(unsub)
        if hasattr(entry, "async_on_unload"):
            entry.async_on_unload(unsub)
