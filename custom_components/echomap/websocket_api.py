"""Home Assistant WebSocket API handlers for EchoMap (Phase 4 Lot 1)."""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable

try:
    from homeassistant.components import websocket_api
    from homeassistant.core import HomeAssistant, callback
    import voluptuous as vol
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    vol = None  # type: ignore[assignment]
    HomeAssistant = Any  # type: ignore[misc,assignment]

    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    class _FallbackWebsocketAPI:
        @staticmethod
        def websocket_command(schema: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
            def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
                func._ws_schema = schema  # type: ignore[attr-defined]
                return func

            return _decorator

        @staticmethod
        def async_response(func: Callable[..., Any]) -> Callable[..., Any]:
            return func

        @staticmethod
        def require_admin(func: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(func)
            async def _wrapper(hass: Any, connection: Any, msg: dict[str, Any]) -> Any:
                user = getattr(connection, "user", None)
                if user is None or not bool(getattr(user, "is_admin", False)):
                    connection.send_error(
                        msg["id"], "unauthorized", "Admin privileges required"
                    )
                    return None
                return await func(hass, connection, msg)

            return _wrapper

        @staticmethod
        def event_message(msg_id: Any, event: Any) -> dict[str, Any]:
            return {"id": msg_id, "type": "event", "event": event}

        @staticmethod
        def async_register_command(hass: Any, handler: Callable[..., Any]) -> None:
            registered = hass.data.setdefault("_ws_commands", [])
            registered.append(handler)

    websocket_api = _FallbackWebsocketAPI()  # type: ignore[assignment]

from .const import (
    DATA_HUB,
    DATA_WS_REGISTERED,
    DOMAIN,
    WS_TYPE_SAVE_LAYOUT,
    WS_TYPE_SUBSCRIBE_MAP,
)

if vol is not None:
    _SUBSCRIBE_SCHEMA = {vol.Required("type"): WS_TYPE_SUBSCRIBE_MAP}
    _SAVE_LAYOUT_SCHEMA = {
        vol.Required("type"): WS_TYPE_SAVE_LAYOUT,
        vol.Optional("inferred_walls"): list,
        vol.Optional("nodes"): list,
        vol.Optional("rooms"): list,
        vol.Optional("bounds"): dict,
        vol.Optional("node_floor_overrides"): dict,
        vol.Optional("floors"): list,
        vol.Optional("stairs"): list,
        vol.Optional("room_layouts"): dict,
        vol.Optional("node_positions"): dict,
    }
else:
    _SUBSCRIBE_SCHEMA = {"type": WS_TYPE_SUBSCRIBE_MAP}
    _SAVE_LAYOUT_SCHEMA = {"type": WS_TYPE_SAVE_LAYOUT}


@websocket_api.websocket_command(_SUBSCRIBE_SCHEMA)
@websocket_api.async_response
async def ws_subscribe_map(
    hass: HomeAssistant,
    connection: Any,
    msg: dict[str, Any],
) -> None:
    """Subscribe to real-time EchoMap spatial snapshots (2-5 Hz)."""
    msg_id = msg["id"]
    hub = hass.data.get(DOMAIN, {}).get(DATA_HUB)
    if hub is None:
        connection.send_error(msg_id, "not_ready", "EchoMap hub is not initialized")
        return

    @callback
    def _send_snapshot(snapshot: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, snapshot))

    unsub = await hub.async_subscribe(_send_snapshot, emit_initial=False)
    connection.subscriptions[msg_id] = unsub
    connection.send_result(msg_id)

    initial = hub.latest_snapshot
    if initial is None:
        try:
            initial = await hub.async_fetch_snapshot()
        except Exception:
            initial = None
    if initial is not None:
        _send_snapshot(initial)


@websocket_api.require_admin
@websocket_api.websocket_command(_SAVE_LAYOUT_SCHEMA)
@websocket_api.async_response
async def ws_save_layout(
    hass: HomeAssistant,
    connection: Any,
    msg: dict[str, Any],
) -> None:
    """Admin-only WebSocket command to persist manual wall/node layout overrides."""
    msg_id = msg["id"]
    user = getattr(connection, "user", None)
    if user is None or not bool(getattr(user, "is_admin", False)):
        connection.send_error(msg_id, "unauthorized", "Admin privileges required")
        return

    hub = hass.data.get(DOMAIN, {}).get(DATA_HUB)
    if hub is None:
        connection.send_error(msg_id, "not_ready", "EchoMap hub is not initialized")
        return

    layout_payload = {
        key: msg[key]
        for key in (
            "inferred_walls",
            "nodes",
            "rooms",
            "bounds",
            "node_floor_overrides",
            "floors",
            "stairs",
            "room_layouts",
            "node_positions",
        )
        if key in msg
    }
    result = await hub.async_save_layout(layout_payload)
    connection.send_result(msg_id, result)


async def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register EchoMap WebSocket commands once per Home Assistant instance."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get(DATA_WS_REGISTERED):
        return
    websocket_api.async_register_command(hass, ws_subscribe_map)
    websocket_api.async_register_command(hass, ws_save_layout)
    domain_data[DATA_WS_REGISTERED] = True
