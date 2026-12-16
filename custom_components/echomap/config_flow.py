"""Config flow and options flow for the EchoMap integration."""

from __future__ import annotations

import math
from typing import Any, Callable
from urllib.parse import urlparse

try:
    from homeassistant import config_entries
    from homeassistant.core import callback
    from homeassistant.data_entry_flow import AbortFlow
    from homeassistant.helpers import selector
    import voluptuous as vol
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    vol = None  # type: ignore[assignment]
    selector = None  # type: ignore[assignment]

    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    class AbortFlow(Exception):  # type: ignore[no-redef]
        """Fallback AbortFlow matching Home Assistant's exception interface."""

        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    class _FallbackBaseFlow:
        hass: Any = None
        context: dict[str, Any]

        def __init__(self) -> None:
            self.context = {}

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders,
            }

        def async_create_entry(
            self,
            *,
            title: str,
            data: dict[str, Any],
            options: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            result: dict[str, Any] = {
                "type": "create_entry",
                "title": title,
                "data": data,
            }
            if options is not None:
                result["options"] = options
            return result

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

    class _FallbackConfigFlow(_FallbackBaseFlow):
        domain: str | None = None
        _unique_id: str | None = None

        def __init_subclass__(
            cls, domain: str | None = None, **kwargs: Any
        ) -> None:
            super().__init_subclass__(**kwargs)
            if domain is not None:
                cls.domain = domain

        async def async_set_unique_id(self, unique_id: str | None = None) -> None:
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            if not self._unique_id or self.hass is None:
                return
            entries_mgr = getattr(self.hass, "config_entries", None)
            if entries_mgr is None or not hasattr(entries_mgr, "async_entries"):
                return
            for entry in entries_mgr.async_entries(self.domain):
                if getattr(entry, "unique_id", None) == self._unique_id:
                    raise AbortFlow("already_configured")

    class _FallbackOptionsFlow(_FallbackBaseFlow):
        """Fallback OptionsFlow."""

    class _FallbackConfigEntries:
        ConfigFlow = _FallbackConfigFlow
        OptionsFlow = _FallbackOptionsFlow

    config_entries = _FallbackConfigEntries()  # type: ignore[assignment]

from .const import (
    CONF_AUTO_DISCOVER,
    CONF_CSI_BREATHING_THRESHOLD,
    CONF_CSI_FTM_ONLY,
    CONF_CSI_PRESENCE_THRESHOLD,
    CONF_CSI_SENSORS,
    CONF_DETERMINISTIC_ENTITIES,
    CONF_ENGINE_URL,
    CONF_ENTRY_DOOR_SENSORS,
    CONF_EXCLUDED_ENTITIES,
    CONF_FTM_DELTA_THRESHOLD_M,
    CONF_INACTIVITY_TIMEOUT_SECONDS,
    CONF_LQI_DELTA_THRESHOLD,
    CONF_PLUG_POWER_THRESHOLD_W,
    CONF_POLL_INTERVAL,
    CONF_ROOM_ENTITIES,
    CONF_TRACKED_PEOPLE,
    DEFAULT_AUTO_DISCOVER,
    DEFAULT_CSI_BREATHING_THRESHOLD,
    DEFAULT_CSI_FTM_ONLY,
    DEFAULT_CSI_PRESENCE_THRESHOLD,
    DEFAULT_ENGINE_URL,
    DEFAULT_FTM_DELTA_THRESHOLD_M,
    DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
    DEFAULT_LQI_DELTA_THRESHOLD,
    DEFAULT_PLUG_POWER_THRESHOLD_W,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DOMAIN,
)


def _validate_engine_url(raw: Any) -> str | None:
    """Validate and normalize the Add-on HTTP base URL."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return cleaned


def _validate_poll_interval(raw: Any) -> float | None:
    """Validate the polling interval in seconds (0.02s to 5.0s)."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0.02 or value > 5.0:
        return None
    return round(value, 3)


def _normalize_entity_list(raw: Any) -> list[str]:
    """Normalize an entity list from HA selector output or comma-separated text."""
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(part).strip() for part in raw]
    else:
        return []

    seen: set[str] = set()
    normalized: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            normalized.append(item)
    return normalized


def _build_user_schema(default_url: str, default_interval: float) -> Any:
    if vol is None:
        return {
            CONF_ENGINE_URL: default_url,
            CONF_POLL_INTERVAL: default_interval,
        }
    return vol.Schema(
        {
            vol.Required(CONF_ENGINE_URL, default=default_url): str,
            vol.Required(CONF_POLL_INTERVAL, default=default_interval): vol.Coerce(
                float
            ),
        }
    )


def _number_selector_field(
    *, min_val: float, max_val: float, step: float, unit: str | None = None
) -> Any:
    if selector is not None and hasattr(selector, "NumberSelector"):
        cfg_kwargs: dict[str, Any] = {
            "min": min_val,
            "max": max_val,
            "step": step,
            "mode": selector.NumberSelectorMode.BOX,
        }
        if unit:
            cfg_kwargs["unit_of_measurement"] = unit
        return selector.NumberSelector(selector.NumberSelectorConfig(**cfg_kwargs))
    return vol.Coerce(float) if vol is not None else float


def _clamp_float_option(raw: Any, default: float, min_val: float, max_val: float) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(val):
        return default
    return round(min(max_val, max(min_val, val)), 4)


def _entity_selector_field(domain: str | list[str] | None = None) -> Any:
    if selector is not None:
        if domain is not None:
            return selector.EntitySelector(
                selector.EntitySelectorConfig(domain=domain, multiple=True)
            )
        return selector.EntitySelector(selector.EntitySelectorConfig(multiple=True))
    return list


def _build_options_schema(options: dict[str, Any], data: dict[str, Any]) -> Any:
    default_interval = options.get(
        CONF_POLL_INTERVAL,
        data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_SECONDS),
    )
    default_auto_discover = bool(
        options.get(CONF_AUTO_DISCOVER, DEFAULT_AUTO_DISCOVER)
    )
    default_csi_ftm_only = bool(
        options.get(CONF_CSI_FTM_ONLY, DEFAULT_CSI_FTM_ONLY)
    )
    default_excluded = _normalize_entity_list(options.get(CONF_EXCLUDED_ENTITIES, []))
    default_rooms = _normalize_entity_list(options.get(CONF_ROOM_ENTITIES, []))
    default_det = _normalize_entity_list(options.get(CONF_DETERMINISTIC_ENTITIES, []))
    default_csi = _normalize_entity_list(options.get(CONF_CSI_SENSORS, []))
    default_entry_doors = _normalize_entity_list(
        options.get(CONF_ENTRY_DOOR_SENSORS, [])
    )
    default_people = _normalize_entity_list(options.get(CONF_TRACKED_PEOPLE, []))
    default_csi_presence = _clamp_float_option(
        options.get(CONF_CSI_PRESENCE_THRESHOLD, DEFAULT_CSI_PRESENCE_THRESHOLD),
        DEFAULT_CSI_PRESENCE_THRESHOLD,
        0.01,
        5.0,
    )
    default_csi_breathing = _clamp_float_option(
        options.get(CONF_CSI_BREATHING_THRESHOLD, DEFAULT_CSI_BREATHING_THRESHOLD),
        DEFAULT_CSI_BREATHING_THRESHOLD,
        0.01,
        5.0,
    )
    default_ftm_delta = _clamp_float_option(
        options.get(CONF_FTM_DELTA_THRESHOLD_M, DEFAULT_FTM_DELTA_THRESHOLD_M),
        DEFAULT_FTM_DELTA_THRESHOLD_M,
        0.05,
        3.0,
    )
    default_lqi_delta = _clamp_float_option(
        options.get(CONF_LQI_DELTA_THRESHOLD, DEFAULT_LQI_DELTA_THRESHOLD),
        DEFAULT_LQI_DELTA_THRESHOLD,
        1.0,
        60.0,
    )
    default_plug_w = _clamp_float_option(
        options.get(CONF_PLUG_POWER_THRESHOLD_W, DEFAULT_PLUG_POWER_THRESHOLD_W),
        DEFAULT_PLUG_POWER_THRESHOLD_W,
        1.0,
        500.0,
    )
    default_inactivity_s = _clamp_float_option(
        options.get(
            CONF_INACTIVITY_TIMEOUT_SECONDS, DEFAULT_INACTIVITY_TIMEOUT_SECONDS
        ),
        DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
        0.0,
        120.0,
    )

    if vol is None:
        return {
            CONF_POLL_INTERVAL: default_interval,
            CONF_AUTO_DISCOVER: default_auto_discover,
            CONF_CSI_FTM_ONLY: default_csi_ftm_only,
            CONF_EXCLUDED_ENTITIES: default_excluded,
            CONF_ROOM_ENTITIES: default_rooms,
            CONF_DETERMINISTIC_ENTITIES: default_det,
            CONF_CSI_SENSORS: default_csi,
            CONF_ENTRY_DOOR_SENSORS: default_entry_doors,
            CONF_TRACKED_PEOPLE: default_people,
            CONF_CSI_PRESENCE_THRESHOLD: default_csi_presence,
            CONF_CSI_BREATHING_THRESHOLD: default_csi_breathing,
            CONF_FTM_DELTA_THRESHOLD_M: default_ftm_delta,
            CONF_LQI_DELTA_THRESHOLD: default_lqi_delta,
            CONF_PLUG_POWER_THRESHOLD_W: default_plug_w,
            CONF_INACTIVITY_TIMEOUT_SECONDS: default_inactivity_s,
        }

    entity_sel = _entity_selector_field()
    entry_door_sel = _entity_selector_field("binary_sensor")
    people_sel = _entity_selector_field(["person", "device_tracker"])
    return vol.Schema(
        {
            vol.Required(CONF_POLL_INTERVAL, default=default_interval): vol.Coerce(
                float
            ),
            vol.Optional(CONF_AUTO_DISCOVER, default=default_auto_discover): bool,
            vol.Optional(CONF_CSI_FTM_ONLY, default=default_csi_ftm_only): bool,
            vol.Optional(CONF_EXCLUDED_ENTITIES, default=default_excluded): entity_sel,
            vol.Optional(CONF_ROOM_ENTITIES, default=default_rooms): entity_sel,
            vol.Optional(
                CONF_DETERMINISTIC_ENTITIES, default=default_det
            ): entity_sel,
            vol.Optional(CONF_CSI_SENSORS, default=default_csi): entity_sel,
            vol.Optional(
                CONF_ENTRY_DOOR_SENSORS, default=default_entry_doors
            ): entry_door_sel,
            vol.Optional(CONF_TRACKED_PEOPLE, default=default_people): people_sel,
            vol.Optional(
                CONF_CSI_PRESENCE_THRESHOLD, default=default_csi_presence
            ): _number_selector_field(min_val=0.01, max_val=5.0, step=0.01),
            vol.Optional(
                CONF_CSI_BREATHING_THRESHOLD, default=default_csi_breathing
            ): _number_selector_field(min_val=0.01, max_val=5.0, step=0.01),
            vol.Optional(
                CONF_FTM_DELTA_THRESHOLD_M, default=default_ftm_delta
            ): _number_selector_field(min_val=0.05, max_val=3.0, step=0.05, unit="m"),
            vol.Optional(
                CONF_LQI_DELTA_THRESHOLD, default=default_lqi_delta
            ): _number_selector_field(min_val=1.0, max_val=60.0, step=1.0),
            vol.Optional(
                CONF_PLUG_POWER_THRESHOLD_W, default=default_plug_w
            ): _number_selector_field(min_val=1.0, max_val=500.0, step=1.0, unit="W"),
            vol.Optional(
                CONF_INACTIVITY_TIMEOUT_SECONDS, default=default_inactivity_s
            ): _number_selector_field(min_val=0.0, max_val=120.0, step=0.5, unit="s"),
        }
    )


class EchoMapConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the EchoMap UI configuration flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Handle the initial step where the user sets engine URL and refresh rate."""
        errors: dict[str, str] = {}
        default_url = DEFAULT_ENGINE_URL
        default_interval = DEFAULT_POLL_INTERVAL_SECONDS

        if user_input is not None:
            raw_url = user_input.get(CONF_ENGINE_URL, DEFAULT_ENGINE_URL)
            raw_interval = user_input.get(
                CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_SECONDS
            )
            default_url = str(raw_url)
            try:
                default_interval = float(raw_interval)
            except (TypeError, ValueError):
                default_interval = DEFAULT_POLL_INTERVAL_SECONDS

            normalized_url = _validate_engine_url(raw_url)
            if normalized_url is None:
                errors["base"] = "invalid_url"
            else:
                poll_interval = _validate_poll_interval(raw_interval)
                if poll_interval is None:
                    errors["base"] = "invalid_poll_interval"
                else:
                    await self.async_set_unique_id(normalized_url)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"EchoMap ({normalized_url})",
                        data={
                            CONF_ENGINE_URL: normalized_url,
                            CONF_POLL_INTERVAL: poll_interval,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=_build_user_schema(default_url, default_interval),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> EchoMapOptionsFlow:
        """Return the options flow handler for EchoMap."""
        return EchoMapOptionsFlow(config_entry)


class EchoMapOptionsFlow(config_entries.OptionsFlow):
    """Handle EchoMap options (refresh interval and entity associations)."""

    def __init__(self, config_entry: Any) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Manage EchoMap entity associations and refresh interval."""
        errors: dict[str, str] = {}
        entry_options = dict(getattr(self._config_entry, "options", {}) or {})
        entry_data = dict(getattr(self._config_entry, "data", {}) or {})

        if user_input is not None:
            raw_interval = user_input.get(
                CONF_POLL_INTERVAL,
                entry_options.get(
                    CONF_POLL_INTERVAL,
                    entry_data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_SECONDS),
                ),
            )
            poll_interval = _validate_poll_interval(raw_interval)
            if poll_interval is None:
                errors["base"] = "invalid_poll_interval"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_POLL_INTERVAL: poll_interval,
                        CONF_AUTO_DISCOVER: bool(
                            user_input.get(CONF_AUTO_DISCOVER, DEFAULT_AUTO_DISCOVER)
                        ),
                        CONF_CSI_FTM_ONLY: bool(
                            user_input.get(CONF_CSI_FTM_ONLY, DEFAULT_CSI_FTM_ONLY)
                        ),
                        CONF_EXCLUDED_ENTITIES: _normalize_entity_list(
                            user_input.get(CONF_EXCLUDED_ENTITIES)
                        ),
                        CONF_ROOM_ENTITIES: _normalize_entity_list(
                            user_input.get(CONF_ROOM_ENTITIES)
                        ),
                        CONF_DETERMINISTIC_ENTITIES: _normalize_entity_list(
                            user_input.get(CONF_DETERMINISTIC_ENTITIES)
                        ),
                        CONF_CSI_SENSORS: _normalize_entity_list(
                            user_input.get(CONF_CSI_SENSORS)
                        ),
                        CONF_ENTRY_DOOR_SENSORS: _normalize_entity_list(
                            user_input.get(CONF_ENTRY_DOOR_SENSORS)
                        ),
                        CONF_TRACKED_PEOPLE: _normalize_entity_list(
                            user_input.get(CONF_TRACKED_PEOPLE)
                        ),
                        CONF_CSI_PRESENCE_THRESHOLD: _clamp_float_option(
                            user_input.get(
                                CONF_CSI_PRESENCE_THRESHOLD,
                                DEFAULT_CSI_PRESENCE_THRESHOLD,
                            ),
                            DEFAULT_CSI_PRESENCE_THRESHOLD,
                            0.01,
                            5.0,
                        ),
                        CONF_CSI_BREATHING_THRESHOLD: _clamp_float_option(
                            user_input.get(
                                CONF_CSI_BREATHING_THRESHOLD,
                                DEFAULT_CSI_BREATHING_THRESHOLD,
                            ),
                            DEFAULT_CSI_BREATHING_THRESHOLD,
                            0.01,
                            5.0,
                        ),
                        CONF_FTM_DELTA_THRESHOLD_M: _clamp_float_option(
                            user_input.get(
                                CONF_FTM_DELTA_THRESHOLD_M,
                                DEFAULT_FTM_DELTA_THRESHOLD_M,
                            ),
                            DEFAULT_FTM_DELTA_THRESHOLD_M,
                            0.05,
                            3.0,
                        ),
                        CONF_LQI_DELTA_THRESHOLD: _clamp_float_option(
                            user_input.get(
                                CONF_LQI_DELTA_THRESHOLD, DEFAULT_LQI_DELTA_THRESHOLD
                            ),
                            DEFAULT_LQI_DELTA_THRESHOLD,
                            1.0,
                            60.0,
                        ),
                        CONF_PLUG_POWER_THRESHOLD_W: _clamp_float_option(
                            user_input.get(
                                CONF_PLUG_POWER_THRESHOLD_W,
                                DEFAULT_PLUG_POWER_THRESHOLD_W,
                            ),
                            DEFAULT_PLUG_POWER_THRESHOLD_W,
                            1.0,
                            500.0,
                        ),
                        CONF_INACTIVITY_TIMEOUT_SECONDS: _clamp_float_option(
                            user_input.get(
                                CONF_INACTIVITY_TIMEOUT_SECONDS,
                                DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
                            ),
                            DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
                            0.0,
                            120.0,
                        ),
                    },
                )

        return self.async_show_form(
            step_id="init",
            data_schema=_build_options_schema(entry_options, entry_data),
            errors=errors,
        )
