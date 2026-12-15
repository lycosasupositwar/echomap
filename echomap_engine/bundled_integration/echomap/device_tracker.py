"""Device tracker platform for EchoMap spatial target coordinates."""

from __future__ import annotations

from typing import Any, Callable, Mapping

try:
    from homeassistant.components.device_tracker import SourceType, TrackerEntity
    from homeassistant.config_entries import ConfigEntry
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

    class SourceType:  # type: ignore[no-redef]
        """Fallback SourceType enum values."""

        ROUTER = "router"

    class TrackerEntity:  # type: ignore[no-redef]
        """Fallback TrackerEntity for environments without Home Assistant."""

        hass: Any = None

        def async_write_ha_state(self) -> None:
            return None

from .const import DATA_ENTRIES, DATA_HUB, DOMAIN


def _to_float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class EchoMapTargetTracker(TrackerEntity):
    """Local device tracker representing a tracked spatial target (person_1, ...)."""

    def __init__(
        self,
        entry_id: str,
        target_id: str,
        initial_target: Mapping[str, Any] | None = None,
        hub: Any = None,
    ) -> None:
        self._entry_id = entry_id
        self._target_id = target_id
        self._hub = hub
        self._is_present: bool = initial_target is not None
        self._x: float | None = None
        self._y: float | None = None
        self._z: float | None = None
        self._floor_id: str | None = None
        self._accuracy_m: float | None = None
        self._motion_state: str = "unknown"
        self._area_id: str | None = None
        self._detected_by: list[str] = []
        self._primary_sensor: str | None = None
        self._display_name: str | None = None
        self._identity_id: str | None = None
        self._identity_source: str | None = None
        if initial_target is not None:
            self._apply_target_fields(initial_target)

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_tracker_{self._target_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name="EchoMap",
            manufacturer="EchoMap",
        )

    @property
    def name(self) -> str:
        return f"EchoMap {self._target_id}"

    @property
    def should_poll(self) -> bool:
        return False

    @property
    def source_type(self) -> str:
        return SourceType.ROUTER

    @property
    def location_name(self) -> str:
        if self._hub is not None:
            snapshot = getattr(self._hub, "latest_snapshot", None)
            if isinstance(snapshot, Mapping):
                targets = snapshot.get("targets")
                if isinstance(targets, list):
                    is_active = any(
                        isinstance(t, Mapping)
                        and str(t.get("id") or "") == self._target_id
                        for t in targets
                    )
                    return "home" if is_active else "not_home"
        return "home" if self._is_present else "not_home"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "target_id": self._target_id,
            "display_name": self._display_name,
            "identity_id": self._identity_id,
            "identity_source": self._identity_source,
            "x": self._x,
            "y": self._y,
            "z": self._z,
            "floor_id": self._floor_id,
            "area_id": self._area_id,
            "accuracy_m": self._accuracy_m,
            "state": self._motion_state,
            "detected_by": list(self._detected_by),
            "primary_sensor": self._primary_sensor,
        }

    def _apply_target_fields(self, target: Mapping[str, Any]) -> None:
        self._is_present = True
        self._x = _to_float_or_none(target.get("x"))
        self._y = _to_float_or_none(target.get("y"))
        self._z = _to_float_or_none(target.get("z"))
        raw_floor = target.get("floor_id")
        self._floor_id = str(raw_floor).strip() if raw_floor else None
        self._accuracy_m = _to_float_or_none(target.get("accuracy_m"))
        raw_state = target.get("state")
        self._motion_state = str(raw_state) if raw_state is not None else "unknown"
        raw_area = target.get("area_id")
        self._area_id = str(raw_area).strip() if raw_area else None

        raw_detected = target.get("detected_by")
        detected: list[str] = []
        if isinstance(raw_detected, (list, tuple)):
            for item in raw_detected:
                sid = str(item or "").strip()
                if sid and sid not in detected:
                    detected.append(sid)
        self._detected_by = detected

        raw_primary = target.get("primary_sensor")
        primary = str(raw_primary).strip() if raw_primary else None
        if primary is None and detected:
            primary = detected[0]
        self._primary_sensor = primary

        raw_disp = target.get("display_name")
        self._display_name = str(raw_disp).strip() if raw_disp else None
        raw_ident = target.get("identity_id")
        self._identity_id = str(raw_ident).strip() if raw_ident else None
        raw_src = target.get("identity_source")
        self._identity_source = str(raw_src).strip() if raw_src else None

    def update_from_target(self, target: Mapping[str, Any]) -> None:
        """Update target spatial attributes from an EchoMap snapshot."""
        self._apply_target_fields(target)
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    def mark_missing(self) -> None:
        """Mark target as absent when omitted from the latest snapshot."""
        self._is_present = False
        self._motion_state = "absent"
        self._area_id = None
        self._detected_by = []
        self._primary_sensor = None
        self._display_name = None
        self._identity_id = None
        self._identity_source = None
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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EchoMap target device_tracker entities from a ConfigEntry."""
    hub, unsubs = _resolve_hub_and_unsubs(hass, entry)
    if hub is None:
        return

    trackers: dict[str, EchoMapTargetTracker] = {}
    registered_unique_ids: set[str] = set()

    @callback
    def _handle_snapshot(snapshot: Mapping[str, Any]) -> None:
        raw_targets = snapshot.get("targets", [])
        if raw_targets is None:
            targets: list[Any] = []
        elif isinstance(raw_targets, list):
            targets = raw_targets
        else:
            return

        new_entities: list[EchoMapTargetTracker] = []
        seen_ids: set[str] = set()

        for target in targets:
            if not isinstance(target, Mapping):
                continue
            raw_id = target.get("id")
            if not raw_id:
                continue
            target_id = str(raw_id)
            seen_ids.add(target_id)
            if target_id not in trackers:
                tracker = EchoMapTargetTracker(
                    entry.entry_id, target_id, target, hub=hub
                )
                trackers[target_id] = tracker
                if tracker.unique_id not in registered_unique_ids:
                    registered_unique_ids.add(tracker.unique_id)
                    new_entities.append(tracker)
            else:
                trackers[target_id].update_from_target(target)

        for target_id, tracker in trackers.items():
            if target_id not in seen_ids:
                tracker.mark_missing()

        if new_entities:
            async_add_entities(new_entities)

    unsub = await hub.async_subscribe(_handle_snapshot, emit_initial=True)
    if isinstance(unsubs, list):
        unsubs.append(unsub)
    if hasattr(entry, "async_on_unload"):
        entry.async_on_unload(unsub)
