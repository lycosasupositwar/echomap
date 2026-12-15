"""Button platform for EchoMap manual baseline recalibration."""

from __future__ import annotations

from typing import Any, Callable

try:
    from homeassistant.components.button import ButtonEntity
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.device_registry import DeviceInfo
    from homeassistant.helpers.entity_platform import AddEntitiesCallback
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    ConfigEntry = Any  # type: ignore[misc,assignment]
    HomeAssistant = Any  # type: ignore[misc,assignment]
    DeviceInfo = dict  # type: ignore[misc,assignment]
    AddEntitiesCallback = Callable[[list[Any]], None]  # type: ignore[misc,assignment]

    class ButtonEntity:  # type: ignore[no-redef]
        """Fallback ButtonEntity for environments without Home Assistant."""

        hass: Any = None

        def async_write_ha_state(self) -> None:
            return None

from .const import DATA_ENTRIES, DATA_HUB, DOMAIN


class EchoMapCalibrateButton(ButtonEntity):
    """Button entity triggering manual RF baseline recalibration on the engine."""

    _attr_translation_key = "calibrate"
    _attr_has_entity_name = True

    def __init__(self, entry_id: str, hub: Any) -> None:
        self._entry_id = entry_id
        self._hub = hub
        self._last_calibration_ts: float | None = None
        self._last_status: str | None = None

    @property
    def unique_id(self) -> str:
        return f"{self._entry_id}_calibrate"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name="EchoMap",
            manufacturer="EchoMap",
        )

    @property
    def name(self) -> str:
        return "EchoMap Recalibrate"

    @property
    def icon(self) -> str:
        return "mdi:radar"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "last_calibration_ts": self._last_calibration_ts,
            "last_status": self._last_status,
        }

    async def async_press(self) -> None:
        """Trigger manual calibration on the EchoMap engine."""
        result = await self._hub.async_calibrate(reason="manual")
        self._last_calibration_ts = result.get("timestamp")
        self._last_status = str(result.get("status", "calibrated"))
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()


def _resolve_hub(hass: HomeAssistant, entry: ConfigEntry) -> Any:
    domain_data = hass.data.get(DOMAIN, {})
    entries_store = domain_data.get(DATA_ENTRIES, {})
    entry_record = entries_store.get(getattr(entry, "entry_id", None))
    if isinstance(entry_record, dict) and entry_record.get("hub") is not None:
        return entry_record["hub"]
    return domain_data.get(DATA_HUB)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up EchoMap button entities for a ConfigEntry."""
    hub = _resolve_hub(hass, entry)
    if hub is None:
        return
    async_add_entities([EchoMapCalibrateButton(entry.entry_id, hub)])
