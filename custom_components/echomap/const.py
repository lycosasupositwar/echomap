"""Constants for the EchoMap integration."""

from __future__ import annotations

DOMAIN = "echomap"

FRONTEND_URL_BASE = "/echomap"
FRONTEND_CARD_FILENAME = "echomap-card.js"
FRONTEND_CARD_URL = f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}"

DEFAULT_LQI_POLL_INTERVAL = 900
DEFAULT_ENGINE_URL = "http://localhost:8765"
DEFAULT_POLL_INTERVAL_SECONDS = 0.25

CONF_DETERMINISTIC_ENTITIES = "deterministic_entities"
CONF_ENGINE_URL = "engine_url"
CONF_POLL_INTERVAL = "poll_interval"

DATA_FRONTEND_REGISTERED = "frontend_registered"
DATA_DETERMINISTIC_UNSUB = "deterministic_unsub"
DATA_HUB = "hub"
DATA_WS_REGISTERED = "ws_registered"

WS_TYPE_SUBSCRIBE_MAP = "echomap/subscribe_map"
WS_TYPE_SAVE_LAYOUT = "echomap/save_layout"
