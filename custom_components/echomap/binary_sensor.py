"""Binary sensor platform for EchoMap room and subzone occupancy."""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping

try:
    from homeassistant.components.binary_sensor import (
        BinarySensorDeviceClass,
        BinarySensorEntity,
    )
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

    class BinarySensorDeviceClass:  # type: ignore[no-redef]
        """Fallback BinarySensorDeviceClass values."""

        OCCUPANCY = "occupancy"
        CONNECTIVITY = "connectivity"

    class EntityCategory:  # type: ignore[no-redef]
        """Fallback EntityCategory values."""

        DIAGNOSTIC = "diagnostic"

    class BinarySensorEntity:  # type: ignore[no-redef]
        """Fallback BinarySensorEntity for environments without Home Assistant."""

        hass: Any = None

        def async_write_ha_state(self) -> None:
            return None

from .const import CONF_ROOM_ENTITIES, DATA_ENTRIES, DATA_HUB, DOMAIN


class EchoMapEngineConnectedBinarySensor(BinarySensorEntity):
    """Diagnostic connectivity binary sensor for the EchoMap engine Add-on."""

    _attr_has_entity_name = True
    _attr_translation_key = "echomap_engine_connected"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry_id: str, hub: Any) -> None:
        self._entry_id = entry_id
        self._hub = hub

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_echomap_engine_connected"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name="EchoMap",
            manufacturer="EchoMap",
        )

    @property
    def device_class(self) -> str:
        return BinarySensorDeviceClass.CONNECTIVITY

    @property
    def entity_category(self) -> str:
        return EntityCategory.DIAGNOSTIC

    @property
    def should_poll(self) -> bool:
        return False

    @property
    def is_on(self) -> bool:
        return bool(getattr(self._hub, "engine_connected", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "engine_url": getattr(self._hub, "engine_url", None),
            "engine_mode": getattr(self._hub, "engine_mode", "offline"),
        }

    def refresh_state(self) -> None:
        """Push updated connectivity state to Home Assistant if attached."""
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()


class EchoMapRoomOccupancySensor(BinarySensorEntity):
    """Binary occupancy sensor for an EchoMap room or subzone."""

    def __init__(
        self,
        entry_id: str,
        area_id: str,
        room_name: str,
        occupants: Iterable[str] = (),
    ) -> None:
        self._entry_id = entry_id
        self._area_id = area_id
        self._room_name = room_name
        self._occupants: list[str] = sorted({str(occ) for occ in occupants if occ})

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_occupancy_{self._area_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name="EchoMap",
            manufacturer="EchoMap",
        )

    @property
    def name(self) -> str:
        return f"EchoMap {self._room_name} Occupancy"

    @property
    def should_poll(self) -> bool:
        return False

    @property
    def device_class(self) -> str:
        return BinarySensorDeviceClass.OCCUPANCY

    @property
    def is_on(self) -> bool:
        return bool(self._occupants)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "area_id": self._area_id,
            "occupants": list(self._occupants),
            "occupant_count": len(self._occupants),
        }

    def update_occupancy(
        self, occupants: Iterable[str], room_name: str | None = None
    ) -> None:
        """Update occupants list and push state when attached to Home Assistant."""
        self._occupants = sorted({str(occ) for occ in occupants if occ})
        if room_name:
            self._room_name = str(room_name)
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()


def _resolve_hub_and_unsubs(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[Any, list[Callable[[], None]] | None]:
    domain_data = hass.data.get(DOMAIN, {})
    entries_store = domain_data.get(DATA_ENTRIES, {})
    entry_record = entries_store.get(getattr(entry, "entry_id", None))
    if isinstance(entry_record, dict):
        return entry_record.get("hub"), entry_record.get("unsubs")
    return domain_data.get(DATA_HUB), None


def _collect_zone_names(
    snapshot: Mapping[str, Any],
    configured_rooms: list[str],
    discovered_rooms: Iterable[Mapping[str, Any]] = (),
) -> dict[str, str]:
    zone_names: dict[str, str] = {
        room_id: room_id for room_id in configured_rooms
    }
    for room in discovered_rooms:
        if not isinstance(room, Mapping):
            continue
        raw_area_id = room.get("area_id")
        if raw_area_id:
            area_id = str(raw_area_id).strip()
            if area_id:
                zone_names[area_id] = str(room.get("name") or area_id)

    rooms = snapshot.get("rooms", [])
    if isinstance(rooms, list):
        for room in rooms:
            if not isinstance(room, Mapping):
                continue
            raw_area_id = room.get("area_id")
            if raw_area_id:
                area_id = str(raw_area_id).strip()
                if area_id:
                    zone_names[area_id] = str(room.get("name") or area_id)

            nested_subzones = room.get("subzones", [])
            if isinstance(nested_subzones, list):
                for sub in nested_subzones:
                    if not isinstance(sub, Mapping):
                        continue
                    raw_sub = sub.get("subzone_id") or sub.get("area_id") or sub.get("id")
                    if raw_sub:
                        sub_id = str(raw_sub).strip()
                        if sub_id:
                            zone_names[sub_id] = str(sub.get("name") or sub_id)

    top_subzones = snapshot.get("subzones", [])
    if isinstance(top_subzones, list):
        for sub in top_subzones:
            if not isinstance(sub, Mapping):
                continue
            raw_sub = sub.get("subzone_id") or sub.get("area_id") or sub.get("id")
            if raw_sub:
                sub_id = str(raw_sub).strip()
                if sub_id:
                    zone_names[sub_id] = str(sub.get("name") or sub_id)

    return zone_names


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EchoMap room/subzone occupancy binary_sensor entities."""
    hub, unsubs = _resolve_hub_and_unsubs(hass, entry)
    if hub is None:
        return

    entry_options = dict(getattr(entry, "options", {}) or {})
    configured_rooms = [
        str(room).strip()
        for room in entry_options.get(CONF_ROOM_ENTITIES, [])
        if str(room).strip()
    ]

    discovered_ctx = getattr(hub, "discovered_context", None)
    initial_discovered_rooms: list[dict[str, str]] = []
    if isinstance(discovered_ctx, Mapping):
        for room in discovered_ctx.get("rooms", []) or []:
            if isinstance(room, Mapping) and room.get("area_id"):
                area_id = str(room["area_id"]).strip()
                if area_id:
                    initial_discovered_rooms.append(
                        {"area_id": area_id, "name": str(room.get("name") or area_id)}
                    )

    sensors: dict[str, EchoMapRoomOccupancySensor] = {}
    registered_unique_ids: set[str] = set()
    initial_zones: dict[str, str] = {room_id: room_id for room_id in configured_rooms}
    for room in initial_discovered_rooms:
        initial_zones[room["area_id"]] = room["name"]

    engine_connected_sensor = EchoMapEngineConnectedBinarySensor(entry.entry_id, hub)
    initial_entities: list[BinarySensorEntity] = [engine_connected_sensor]
    registered_unique_ids.add(engine_connected_sensor.unique_id)

    for room_id, room_name in initial_zones.items():
        sensor = EchoMapRoomOccupancySensor(entry.entry_id, room_id, room_name)
        sensors[room_id] = sensor
        if sensor.unique_id not in registered_unique_ids:
            registered_unique_ids.add(sensor.unique_id)
            initial_entities.append(sensor)
    async_add_entities(initial_entities)

    add_state_listener = getattr(hub, "add_state_listener", None)
    if callable(add_state_listener):
        @callback
        def _on_hub_state() -> None:
            engine_connected_sensor.refresh_state()

        state_unsub = add_state_listener(_on_hub_state)
        if isinstance(unsubs, list):
            unsubs.append(state_unsub)
        if hasattr(entry, "async_on_unload"):
            entry.async_on_unload(state_unsub)

    @callback
    def _handle_snapshot(snapshot: Mapping[str, Any]) -> None:
        latest_ctx = getattr(hub, "discovered_context", None)
        latest_discovered_rooms = (
            latest_ctx.get("rooms", [])
            if isinstance(latest_ctx, Mapping)
            and isinstance(latest_ctx.get("rooms"), list)
            else initial_discovered_rooms
        )
        zone_names = _collect_zone_names(
            snapshot,
            configured_rooms,
            discovered_rooms=latest_discovered_rooms,
        )
        occupants_by_zone: dict[str, list[str]] = {
            zone_id: [] for zone_id in zone_names
        }

        targets = snapshot.get("targets", [])
        if isinstance(targets, list):
            for target in targets:
                if not isinstance(target, Mapping):
                    continue
                raw_id = target.get("id")
                if not raw_id:
                    continue
                target_id = str(raw_id)
                for key in ("area_id", "subzone_id"):
                    raw_zone = target.get(key)
                    if not raw_zone:
                        continue
                    zone_id = str(raw_zone).strip()
                    if zone_id:
                        zone_names.setdefault(zone_id, zone_id)
                        occupants_by_zone.setdefault(zone_id, []).append(target_id)

        new_entities: list[EchoMapRoomOccupancySensor] = []
        for zone_id, zone_name in zone_names.items():
            occupants = occupants_by_zone.get(zone_id, [])
            if zone_id not in sensors:
                sensor = EchoMapRoomOccupancySensor(
                    entry.entry_id, zone_id, zone_name, occupants
                )
                sensors[zone_id] = sensor
                if sensor.unique_id not in registered_unique_ids:
                    registered_unique_ids.add(sensor.unique_id)
                    new_entities.append(sensor)
            else:
                sensors[zone_id].update_occupancy(occupants, room_name=zone_name)

        for zone_id, sensor in sensors.items():
            if zone_id not in zone_names:
                sensor.update_occupancy([])

        if new_entities:
            async_add_entities(new_entities)

    unsub = await hub.async_subscribe(_handle_snapshot, emit_initial=True)
    if isinstance(unsubs, list):
        unsubs.append(unsub)
    if hasattr(entry, "async_on_unload"):
        entry.async_on_unload(unsub)
