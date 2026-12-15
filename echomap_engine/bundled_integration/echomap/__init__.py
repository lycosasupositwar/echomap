"""EchoMap Home Assistant integration (Phase 1)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Iterable

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONF_DETERMINISTIC_ENTITIES,
    DATA_DETERMINISTIC_UNSUB,
    DATA_FRONTEND_REGISTERED,
    DOMAIN,
    FRONTEND_CARD_URL,
    FRONTEND_URL_BASE,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Register the Lovelace card static path and extra JS module once."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get(DATA_FRONTEND_REGISTERED):
        return

    frontend_dir = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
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
        "Subscribed to %d deterministic entities for EchoMap Phase 1.",
        len(watched_entities),
    )
    return unsub


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the EchoMap component (Phase 1)."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)

    domain_conf = config.get(DOMAIN, {})
    deterministic_entities = domain_conf.get(CONF_DETERMINISTIC_ENTITIES, [])
    if deterministic_entities:

        @callback
        def _on_deterministic_event(event: Event) -> None:
            new_state = event.data.get("new_state")
            entity_id = event.data.get("entity_id")
            _LOGGER.debug(
                "Deterministic state change: %s -> %s",
                entity_id,
                new_state.state if new_state is not None else None,
            )

        async_register_deterministic_listener(
            hass, deterministic_entities, _on_deterministic_event
        )

    domain_data["phase"] = 1
    return True
