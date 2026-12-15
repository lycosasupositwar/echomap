"""Constants for the EchoMap integration."""

from __future__ import annotations

DOMAIN = "echomap"

FRONTEND_URL_BASE = "/echomap"
FRONTEND_CARD_FILENAME = "echomap-card.js"
FRONTEND_CARD_URL = f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}"

DEFAULT_LQI_POLL_INTERVAL = 900
DEFAULT_ENGINE_URL = "http://127.0.0.1:8765"
DEFAULT_POLL_INTERVAL_SECONDS = 0.25
DEFAULT_AUTO_CALIBRATION_COOLDOWN_SECONDS = 3600.0
DEFAULT_AUTO_DISCOVER = True
DEFAULT_DISCOVERY_DEBOUNCE_SECONDS = 1.0

PLATFORMS: tuple[str, ...] = ("device_tracker", "binary_sensor", "sensor", "button")

CONF_AUTO_DISCOVER = "auto_discover"
CONF_CSI_SENSORS = "csi_sensors"
CONF_DETERMINISTIC_ENTITIES = "deterministic_entities"
CONF_ENGINE_URL = "engine_url"
CONF_ENTRY_DOOR_SENSORS = "entry_door_sensors"
CONF_EXCLUDED_ENTITIES = "excluded_entities"
CONF_POLL_INTERVAL = "poll_interval"
CONF_ROOM_ENTITIES = "room_entities"
CONF_TRACKED_PEOPLE = "tracked_people"

DATA_ENTRIES = "entries"
DATA_FRONTEND_REGISTERED = "frontend_registered"
DATA_DETERMINISTIC_UNSUB = "deterministic_unsub"
DATA_HUB = "hub"
DATA_WS_REGISTERED = "ws_registered"
DATA_ZONE_TRACKER_UNSUB = "zone_tracker_unsub"

EVENT_ZONE_CROSSED = "echomap_zone_crossed"

WS_TYPE_SUBSCRIBE_MAP = "echomap/subscribe_map"
WS_TYPE_SAVE_LAYOUT = "echomap/save_layout"
