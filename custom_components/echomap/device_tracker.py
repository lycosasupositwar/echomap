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
    ) -> None:
        self._entry_id = entry_id
        self._target_id = target_id
        self._x: float | None = None
        self._y: float | None = None
        self._accuracy_m: float | None = None
        self._motion_state: str = "unknown"
        self._area_id: str | None = None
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
        return self._area_id if self._area_id else "not_home"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "target_id": self._target_id,
            "x": self._x,
            "y": self._y,
            "accuracy_m": self._accuracy_m,
            "state": self._motion_state,
            "area_id": self._area_id,
        }

    def _apply_target_fields(self, target: Mapping[str, Any]) -> None:
        self._x = _to_float_or_none(target.get("x"))
        self._y = _to_float_or_none(target.get("y"))
        self._accuracy_m = _to_float_or_none(target.get("accuracy_m"))
        raw_state = target.get("state")
        self._motion_state = str(raw_state) if raw_state is not None else "unknown"
        raw_area = target.get("area_id")
        self._area_id = str(raw_area).strip() if raw_area else None

    def update_from_target(self, target: Mapping[str, Any]) -> None:
        """Update target spatial attributes from an EchoMap snapshot."""
        self._apply_target_fields(target)
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    def mark_missing(self) -> None:
        """Mark target as absent when omitted from the latest snapshot."""
        self._motion_state = "absent"
        self._area_id = None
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
        targets = snapshot.get("targets", [])
        if not isinstance(targets, list):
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
                tracker = EchoMapTargetTracker(entry.entry_id, target_id, target)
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
