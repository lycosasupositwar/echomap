"""Constants for the EchoMap integration."""

from __future__ import annotations

DOMAIN = "echomap"

FRONTEND_URL_BASE = "/echomap"
FRONTEND_CARD_FILENAME = "echomap-card.js"
FRONTEND_CARD_URL = f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}"

DEFAULT_LQI_POLL_INTERVAL = 900
CONF_DETERMINISTIC_ENTITIES = "deterministic_entities"

DATA_FRONTEND_REGISTERED = "frontend_registered"
DATA_DETERMINISTIC_UNSUB = "deterministic_unsub"
