"""EchoMap Home Assistant integration (Phase 5 ConfigEntry + platforms + WS bridge)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import Event, HomeAssistant, callback
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.event import async_track_state_change_event
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    ConfigEntry = Any  # type: ignore[misc,assignment]
    Event = Any  # type: ignore[misc,assignment]
    HomeAssistant = Any  # type: ignore[misc,assignment]

    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    class StaticPathConfig:  # type: ignore[no-redef]
        """Fallback StaticPathConfig for environments without Home Assistant."""

        def __init__(
            self, *, url_path: str, path: str, cache_headers: bool = False
        ) -> None:
            self.url_path = url_path
            self.path = path
            self.cache_headers = cache_headers

    def add_extra_js_url(hass: Any, url: str) -> None:  # type: ignore[misc]
        urls = hass.data.setdefault("_extra_js_urls", [])
        if url not in urls:
            urls.append(url)

    def async_track_state_change_event(  # type: ignore[misc]
        hass: Any, entity_ids: Iterable[str], action: Callable[[Any], Any]
    ) -> Callable[[], None]:
        tracked = hass.data.setdefault("_tracked_state_listeners", [])
        record = (list(entity_ids), action)
        tracked.append(record)

        def _unsub() -> None:
            if record in tracked:
                tracked.remove(record)

        return _unsub

    class _FallbackCV:
        @staticmethod
        def config_entry_only_config_schema(domain: str) -> dict[str, str]:
            return {domain: "config_entry_only"}

    cv = _FallbackCV()  # type: ignore[assignment]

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
    DATA_DETERMINISTIC_UNSUB,
    DATA_ENTRIES,
    DATA_FRONTEND_REGISTERED,
    DATA_HUB,
    DEFAULT_AUTO_DISCOVER,
    DEFAULT_CSI_BREATHING_THRESHOLD,
    DEFAULT_CSI_FTM_ONLY,
    DEFAULT_CSI_PRESENCE_THRESHOLD,
    DEFAULT_ENGINE_URL,
    DEFAULT_FTM_DELTA_THRESHOLD_M,
    DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
    DEFAULT_LQI_DELTA_THRESHOLD,
    DEFAULT_LQI_POLL_INTERVAL,
    DEFAULT_PLUG_POWER_THRESHOLD_W,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DOMAIN,
    FRONTEND_CARD_URL,
    FRONTEND_URL_BASE,
    PLATFORMS,
)
from .hub import EchoMapHub
from .websocket_api import async_register_websocket_commands
from .zigbee_topology import ZigbeeTopologyCollector

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Register the Lovelace card static path and extra JS module once."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get(DATA_FRONTEND_REGISTERED):
        return

    frontend_dir = Path(__file__).parent / "frontend"
    http = getattr(hass, "http", None)
    if http is not None and hasattr(http, "async_register_static_paths"):
        await http.async_register_static_paths(
            [
                StaticPathConfig(
                    url_path=FRONTEND_URL_BASE,
                    path=str(frontend_dir),
                    cache_headers=False,
                )
            ]
        )
    add_extra_js_url(hass, FRONTEND_CARD_URL)
    domain_data[DATA_FRONTEND_REGISTERED] = True
    _LOGGER.debug("Registered EchoMap frontend asset at %s", FRONTEND_CARD_URL)


@callback
def async_register_deterministic_listener(
    hass: HomeAssistant,
    entity_ids: Iterable[str],
    state_callback: Callable[[Event], Any],
) -> Callable[[], None]:
    """Subscribe to deterministic door/window/power-plug/switch state changes."""
    watched_entities = sorted({entity_id for entity_id in entity_ids if entity_id})
    if not watched_entities:
        return lambda: None

    unsub = async_track_state_change_event(hass, watched_entities, state_callback)
    domain_data = hass.data.setdefault(DOMAIN, {})
    unsubs: list[Callable[[], None]] = domain_data.setdefault(
        DATA_DETERMINISTIC_UNSUB, []
    )
    unsubs.append(unsub)
    _LOGGER.debug(
        "Subscribed to %d deterministic entities for EchoMap.",
        len(watched_entities),
    )
    return unsub


def _schedule_nonblocking(hass: Any, coro: Any) -> None:
    """Schedule an async coroutine without blocking the Home Assistant event loop."""
    create_task = getattr(hass, "async_create_task", None)
    if callable(create_task):
        create_task(coro)
        return
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()


def _discover_zigbee_backends(hass: Any) -> tuple[Any, Any]:
    """Best-effort discovery of ZHA gateway or MQTT client in hass.data."""
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return None, None
    zha_gateway = None
    zha_data = data.get("zha")
    if isinstance(zha_data, dict):
        zha_gateway = zha_data.get("gateway") or zha_data.get("application_controller")
    elif zha_data is not None:
        zha_gateway = getattr(zha_data, "gateway_proxy", None) or getattr(
            zha_data, "gateway", None
        )

    mqtt_client = None
    mqtt_data = data.get("mqtt")
    if isinstance(mqtt_data, dict):
        mqtt_client = mqtt_data.get("client")
    elif mqtt_data is not None:
        mqtt_client = getattr(mqtt_data, "client", None)
    return zha_gateway, mqtt_client


def _has_ha_mqtt_or_z2m(hass: Any, zha_gateway: Any, mqtt_client: Any) -> bool:
    """Return True if ZHA, an MQTT client, HA MQTT integration, or Z2M LQI entities exist."""
    if zha_gateway is not None or mqtt_client is not None:
        return True
    data = getattr(hass, "data", None)
    if isinstance(data, dict) and "mqtt" in data:
        return True
    cfg = getattr(hass, "config", None)
    components = getattr(cfg, "components", None)
    if components and "mqtt" in components:
        return True
    states = getattr(hass, "states", None)
    async_all = getattr(states, "async_all", None)
    if callable(async_all):
        try:
            for st in async_all() or ():
                eid = str(getattr(st, "entity_id", "") or "").lower()
                attrs = getattr(st, "attributes", None)
                if eid.endswith("_linkquality") or (
                    isinstance(attrs, dict) and "linkquality" in attrs
                ):
                    return True
        except Exception:
            pass
    return False


def _build_deterministic_ingest_payload(
    entity_id: str | None,
    new_state: Any,
    *,
    area_id: str | None = None,
    is_entry_door: bool | None = None,
) -> dict[str, Any] | None:
    if not entity_id or new_state is None:
        return None
    eid = str(entity_id).strip()
    state_val = str(getattr(new_state, "state", "") or "").strip()
    low_state = state_val.lower()
    if low_state in {"", "unknown", "unavailable"}:
        return None

    attrs = getattr(new_state, "attributes", None)
    attr_area = (
        str(attrs.get("area_id")).strip()
        if isinstance(attrs, dict) and attrs.get("area_id")
        else None
    )
    resolved_area = area_id or attr_area

    if eid.startswith("binary_sensor."):
        door_event: dict[str, Any] = {
            "door_id": eid,
            "is_open": low_state in {"on", "open", "true", "1"},
        }
        if is_entry_door is not None:
            door_event["is_entry_door"] = bool(is_entry_door)
        if resolved_area:
            door_event["area_id"] = resolved_area
        return {"door_events": [door_event]}

    plug_area = resolved_area or "default"
    try:
        power_w = float(state_val)
    except ValueError:
        power_w = 20.0 if low_state in {"on", "true", "1"} else 0.0
    return {
        "plug_states": [
            {
                "entity_id": eid,
                "area_id": plug_area,
                "power_w": power_w,
            }
        ]
    }


def _build_csi_ingest_payload(
    entity_id: str | None, new_state: Any
) -> dict[str, Any] | None:
    if not entity_id or new_state is None:
        return None
    state_val = str(getattr(new_state, "state", "") or "").strip()
    if state_val.lower() in {"", "unavailable", "unknown"}:
        return {"unavailable_sensors": [str(entity_id)]}
    try:
        numeric = float(state_val)
    except ValueError:
        return None
    return {"csi_samples": {str(entity_id): numeric}}


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up global EchoMap Lovelace assets and WebSocket commands."""
    hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)
    await async_register_websocket_commands(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up EchoMap from a UI ConfigEntry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)
    await async_register_websocket_commands(hass)

    entry_data = dict(getattr(entry, "data", {}) or {})
    entry_options = dict(getattr(entry, "options", {}) or {})

    engine_url = str(entry_data.get(CONF_ENGINE_URL, DEFAULT_ENGINE_URL))
    poll_interval = float(
        entry_options.get(
            CONF_POLL_INTERVAL,
            entry_data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_SECONDS),
        )
    )

    hub = EchoMapHub(hass, engine_url=engine_url, poll_interval_s=poll_interval)
    unsubs: list[Callable[[], None]] = []
    entries_store: dict[str, dict[str, Any]] = domain_data.setdefault(DATA_ENTRIES, {})
    entries_store[entry.entry_id] = {"hub": hub, "unsubs": unsubs}
    domain_data[DATA_HUB] = hub

    auto_discover = bool(
        entry_options.get(CONF_AUTO_DISCOVER, DEFAULT_AUTO_DISCOVER)
    )
    excluded_entities = list(entry_options.get(CONF_EXCLUDED_ENTITIES, []) or [])
    manual_rooms = list(entry_options.get(CONF_ROOM_ENTITIES, []) or [])
    manual_det = list(entry_options.get(CONF_DETERMINISTIC_ENTITIES, []) or [])
    manual_csi = list(entry_options.get(CONF_CSI_SENSORS, []) or [])
    entry_door_sensors = list(entry_options.get(CONF_ENTRY_DOOR_SENSORS, []) or [])
    tracked_people = list(entry_options.get(CONF_TRACKED_PEOPLE, []) or [])
    detection_thresholds = {
        CONF_CSI_FTM_ONLY: bool(
            entry_options.get(CONF_CSI_FTM_ONLY, DEFAULT_CSI_FTM_ONLY)
        ),
        CONF_CSI_PRESENCE_THRESHOLD: float(
            entry_options.get(
                CONF_CSI_PRESENCE_THRESHOLD, DEFAULT_CSI_PRESENCE_THRESHOLD
            )
        ),
        CONF_CSI_BREATHING_THRESHOLD: float(
            entry_options.get(
                CONF_CSI_BREATHING_THRESHOLD, DEFAULT_CSI_BREATHING_THRESHOLD
            )
        ),
        CONF_FTM_DELTA_THRESHOLD_M: float(
            entry_options.get(CONF_FTM_DELTA_THRESHOLD_M, DEFAULT_FTM_DELTA_THRESHOLD_M)
        ),
        CONF_LQI_DELTA_THRESHOLD: float(
            entry_options.get(CONF_LQI_DELTA_THRESHOLD, DEFAULT_LQI_DELTA_THRESHOLD)
        ),
        CONF_PLUG_POWER_THRESHOLD_W: float(
            entry_options.get(
                CONF_PLUG_POWER_THRESHOLD_W, DEFAULT_PLUG_POWER_THRESHOLD_W
            )
        ),
        CONF_INACTIVITY_TIMEOUT_SECONDS: float(
            entry_options.get(
                CONF_INACTIVITY_TIMEOUT_SECONDS, DEFAULT_INACTIVITY_TIMEOUT_SECONDS
            )
        ),
    }
    hub.set_detection_thresholds(detection_thresholds)

    active_entity_unsubs: list[Callable[[], None]] = []

    @callback
    def _on_deterministic_event(event: Event) -> None:
        new_state = event.data.get("new_state")
        entity_id = event.data.get("entity_id")
        _LOGGER.debug(
            "Deterministic state change: %s -> %s",
            entity_id,
            new_state.state if new_state is not None else None,
        )
        eid_str = str(entity_id) if entity_id else ""
        known_area = hub.get_entity_area(eid_str) if eid_str else None
        payload = _build_deterministic_ingest_payload(
            entity_id,
            new_state,
            area_id=known_area,
            is_entry_door=hub.is_entry_door(eid_str) if eid_str.startswith("binary_sensor.") else None,
        )
        if payload is not None:
            _schedule_nonblocking(hass, hub.async_push_ingest(payload))

    @callback
    def _on_csi_event(event: Event) -> None:
        payload = _build_csi_ingest_payload(
            event.data.get("entity_id"),
            event.data.get("new_state"),
        )
        if payload is not None:
            _schedule_nonblocking(hass, hub.async_push_ingest(payload))

    @callback
    def _on_resident_event(event: Event) -> None:
        refreshed = hub.refresh_known_people_states()
        _schedule_nonblocking(hass, hub.async_push_ingest({"known_people": refreshed}))

    def _rebind_entity_listeners(context: dict[str, Any]) -> None:
        det_unsubs: list[Callable[[], None]] = domain_data.get(
            DATA_DETERMINISTIC_UNSUB, []
        )
        for old_unsub in list(active_entity_unsubs):
            try:
                old_unsub()
            except Exception:  # pragma: no cover - defensive cleanup
                pass
            if old_unsub in det_unsubs:
                det_unsubs.remove(old_unsub)
            if old_unsub in unsubs:
                unsubs.remove(old_unsub)
        active_entity_unsubs.clear()

        deterministic_entities = list(context.get("deterministic_entities", []) or [])
        if deterministic_entities:
            det_unsub = async_register_deterministic_listener(
                hass, deterministic_entities, _on_deterministic_event
            )
            active_entity_unsubs.append(det_unsub)
            unsubs.append(det_unsub)

        csi_sensors = sorted(
            {str(eid) for eid in (context.get("csi_sensors", []) or []) if eid}
        )
        if csi_sensors:
            csi_unsub = async_track_state_change_event(hass, csi_sensors, _on_csi_event)
            active_entity_unsubs.append(csi_unsub)
            unsubs.append(csi_unsub)

        resident_eids = sorted(
            {
                str(p.get("entity_id"))
                for p in (context.get("known_people", []) or [])
                if isinstance(p, dict) and p.get("entity_id")
            }
        )
        if resident_eids:
            res_unsub = async_track_state_change_event(
                hass, resident_eids, _on_resident_event
            )
            active_entity_unsubs.append(res_unsub)
            unsubs.append(res_unsub)

    await hub.async_refresh_discovery(
        auto_discover=auto_discover,
        excluded_entities=excluded_entities,
        manual_rooms=manual_rooms,
        manual_deterministic=manual_det,
        manual_csi=manual_csi,
        entry_door_sensors=entry_door_sensors,
        tracked_people=tracked_people,
        on_updated=_rebind_entity_listeners,
        push_to_engine=False,
    )
    initial_payload = hub.build_context_ingest_payload()
    if initial_payload:
        _schedule_nonblocking(hass, hub.async_push_ingest(initial_payload))

    if auto_discover:
        reg_unsub = hub.attach_registry_listeners(
            lambda: hub.async_refresh_discovery(
                auto_discover=auto_discover,
                excluded_entities=excluded_entities,
                manual_rooms=manual_rooms,
                manual_deterministic=manual_det,
                manual_csi=manual_csi,
                entry_door_sensors=entry_door_sensors,
                tracked_people=tracked_people,
                on_updated=_rebind_entity_listeners,
                push_to_engine=True,
            )
        )
        if callable(reg_unsub):
            unsubs.append(reg_unsub)

    zha_gateway, mqtt_client = _discover_zigbee_backends(hass)
    if _has_ha_mqtt_or_z2m(hass, zha_gateway, mqtt_client):
        z2m_base_topic = str(
            entry_options.get(
                "z2m_base_topic",
                entry_data.get("z2m_base_topic", "zigbee2mqtt"),
            )
            or "zigbee2mqtt"
        )
        collector = ZigbeeTopologyCollector(
            hass=hass,
            zha_gateway=zha_gateway,
            mqtt_client=mqtt_client,
            z2m_base_topic=z2m_base_topic,
            min_interval_seconds=DEFAULT_LQI_POLL_INTERVAL,
            known_nodes_provider=lambda: hub.discovered_context.get("nodes", []),
            on_snapshot=lambda snap: _schedule_nonblocking(
                hass, hub.async_ingest_topology_snapshot(snap)
            ),
        )
        mqtt_unsub = await collector.async_start()
        if callable(mqtt_unsub):
            unsubs.append(mqtt_unsub)
        topo_unsub = hub.start_topology_polling(
            collector, interval_s=DEFAULT_LQI_POLL_INTERVAL
        )
        if callable(topo_unsub):
            unsubs.append(topo_unsub)

    person_unsub = hub.attach_person_away_listener()
    if callable(person_unsub):
        unsubs.append(person_unsub)

    bus = getattr(hass, "bus", None)
    if bus is not None and hasattr(bus, "async_listen_once"):
        stop_unsub = bus.async_listen_once("homeassistant_stop", hub.async_stop)
        if callable(stop_unsub):
            unsubs.append(stop_unsub)

    if hasattr(entry, "add_update_listener"):
        update_unsub = entry.add_update_listener(async_reload_entry)
        if callable(update_unsub):
            if hasattr(entry, "async_on_unload"):
                entry.async_on_unload(update_unsub)
            else:
                unsubs.append(update_unsub)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    domain_data["phase"] = 5
    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload EchoMap when ConfigEntry options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload EchoMap platforms, listeners, and streaming hub."""
    unload_ok = bool(
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    )
    if not unload_ok:
        return False

    domain_data = hass.data.get(DOMAIN, {})
    entries_store = domain_data.get(DATA_ENTRIES, {})
    entry_record = entries_store.pop(entry.entry_id, None)

    if entry_record is not None:
        det_unsubs: list[Callable[[], None]] = domain_data.get(
            DATA_DETERMINISTIC_UNSUB, []
        )
        for unsub in entry_record.get("unsubs", []):
            try:
                unsub()
            except Exception:  # pragma: no cover - defensive cleanup
                pass
            if unsub in det_unsubs:
                det_unsubs.remove(unsub)

        hub = entry_record.get("hub")
        if hub is not None:
            await hub.async_stop()
            if domain_data.get(DATA_HUB) is hub:
                if entries_store:
                    next_record = next(iter(entries_store.values()))
                    domain_data[DATA_HUB] = next_record.get("hub")
                else:
                    domain_data.pop(DATA_HUB, None)

    return True
