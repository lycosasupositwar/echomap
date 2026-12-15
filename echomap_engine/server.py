"""Lightweight asyncio HTTP server and layout override persistence for EchoMap."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from pathlib import Path
import time
from typing import Any, Callable, Mapping

DEFAULT_LAYOUT_OVERRIDES_PATH = Path("/data/layout_overrides.json")
ALLOWED_LAYOUT_KEYS = ("inferred_walls", "nodes", "rooms", "bounds")
_MAX_BODY_BYTES = 1024 * 1024
_LOGGER = logging.getLogger("echomap_engine.server")

_STATUS_TEXT = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    413: "Payload Too Large",
    500: "Internal Server Error",
}


def sanitize_layout_overrides(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Extract and validate supported manual layout overrides from a payload."""
    if not isinstance(payload, Mapping):
        return {}

    cleaned: dict[str, Any] = {}
    for key in ("inferred_walls", "nodes", "rooms"):
        raw_list = payload.get(key)
        if isinstance(raw_list, list):
            cleaned[key] = [dict(item) for item in raw_list if isinstance(item, Mapping)]

    raw_bounds = payload.get("bounds")
    if isinstance(raw_bounds, Mapping):
        bounds: dict[str, float] = {}
        for dim in ("width_m", "height_m"):
            if dim in raw_bounds:
                try:
                    val = float(raw_bounds[dim])
                    if math.isfinite(val) and val >= 0.0:
                        bounds[dim] = round(val, 3)
                except (TypeError, ValueError):
                    continue
        if bounds:
            cleaned["bounds"] = bounds

    return cleaned


def load_layout_overrides(
    path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> dict[str, Any]:
    """Load persisted manual layout overrides from disk safely."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.warning("Unable to read layout overrides %s (%s)", path, err)
        return {}
    if not isinstance(raw, Mapping):
        return {}
    return sanitize_layout_overrides(raw)


def save_layout_overrides(
    payload: Mapping[str, Any],
    path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> dict[str, Any]:
    """Persist sanitized manual layout overrides to disk."""
    cleaned = sanitize_layout_overrides(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
    return cleaned


def apply_layout_overrides(
    snapshot: Mapping[str, Any],
    overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay persisted manual walls/nodes/rooms/bounds onto a map snapshot."""
    result = dict(snapshot)
    if not overrides:
        return result
    for key in ALLOWED_LAYOUT_KEYS:
        if key not in overrides:
            continue
        val = overrides[key]
        if isinstance(val, list):
            result[key] = [dict(item) if isinstance(item, Mapping) else item for item in val]
        elif isinstance(val, Mapping):
            result[key] = dict(val)
    return result


class EchoMapEngineServer:
    """Asyncio HTTP/1.1 server exposing /health, /snapshot, /layout, /calibrate, and /ingest."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8765,
        snapshot_provider: Callable[[], dict[str, Any]] | None = None,
        layout_path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
        on_layout_saved: Callable[[dict[str, Any]], None] | None = None,
        on_calibrate: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        on_ingest: Callable[[Mapping[str, Any]], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._host = str(host)
        self._port = int(port)
        self._snapshot_provider = snapshot_provider
        self._layout_path = Path(layout_path)
        self._on_layout_saved = on_layout_saved
        self._on_calibrate = on_calibrate
        self._on_ingest = on_ingest
        self._layout_overrides: dict[str, Any] = load_layout_overrides(self._layout_path)
        self._latest_snapshot: dict[str, Any] | None = None
        self._server: asyncio.AbstractServer | None = None

    @property
    def host(self) -> str:
        """Return the configured bind host address."""
        return self._host

    @property
    def bound_port(self) -> int:
        """Return the active bound TCP port (useful when started with port=0)."""
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    @property
    def layout_overrides(self) -> dict[str, Any]:
        """Return a shallow copy of current manual layout overrides."""
        return dict(self._layout_overrides)

    def update_snapshot(self, snapshot: Mapping[str, Any]) -> None:
        """Update the latest cached tracking snapshot."""
        self._latest_snapshot = dict(snapshot)

    def get_snapshot(self) -> dict[str, Any]:
        """Return the latest snapshot merged with any saved layout overrides."""
        if self._snapshot_provider is not None:
            base = dict(self._snapshot_provider())
        elif self._latest_snapshot is not None:
            base = dict(self._latest_snapshot)
        else:
            base = {
                "timestamp": round(time.time(), 3),
                "bounds": {"width_m": 0.0, "height_m": 0.0},
                "rooms": [],
                "inferred_walls": [],
                "targets": [],
            }
        return apply_layout_overrides(base, self._layout_overrides)

    async def start(self) -> None:
        """Start listening for HTTP connections."""
        if self._server is not None:
            return
        self._server = await asyncio.start_server(
            self._handle_client,
            self._host,
            self._port,
        )

    async def stop(self) -> None:
        """Stop the HTTP server cleanly."""
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return

        try:
            head_text = raw_head.decode("latin-1")
            lines = head_text.split("\r\n")
            request_line = lines[0].strip()
            parts = request_line.split()
            if len(parts) < 2:
                await self._send_json(writer, 400, {"error": "malformed_request"})
                return
            method = parts[0].upper()
            path = parts[1].split("?", 1)[0]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            body_bytes = b""
            if "content-length" in headers:
                try:
                    content_len = int(headers["content-length"])
                except ValueError:
                    await self._send_json(writer, 400, {"error": "invalid_content_length"})
                    return
                if content_len < 0:
                    await self._send_json(writer, 400, {"error": "invalid_content_length"})
                    return
                if content_len > _MAX_BODY_BYTES:
                    await self._send_json(writer, 413, {"error": "payload_too_large"})
                    return
                if content_len > 0:
                    body_bytes = await asyncio.wait_for(
                        reader.readexactly(content_len), timeout=5.0
                    )

            await self._dispatch(writer, method, path, body_bytes)
        except Exception as err:  # pragma: no cover - defensive server guard
            _LOGGER.exception("Unhandled HTTP server error: %s", err)
            await self._send_json(writer, 500, {"error": "internal_server_error"})
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _dispatch(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        body_bytes: bytes,
    ) -> None:
        if path == "/health":
            if method != "GET":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            await self._send_json(
                writer,
                200,
                {
                    "status": "ok",
                    "has_snapshot": self._latest_snapshot is not None
                    or self._snapshot_provider is not None,
                    "has_layout_overrides": bool(self._layout_overrides),
                },
            )
            return

        if path == "/snapshot":
            if method != "GET":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            await self._send_json(writer, 200, self.get_snapshot())
            return

        if path == "/layout":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            saved = save_layout_overrides(payload, self._layout_path)
            self._layout_overrides = saved
            if self._on_layout_saved is not None:
                self._on_layout_saved(dict(saved))
            await self._send_json(
                writer,
                200,
                {"status": "saved", "layout": saved},
            )
            return

        if path == "/calibrate":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            if self._on_calibrate is not None:
                result = dict(self._on_calibrate(payload))
                result.setdefault("status", "calibrated")
                result.setdefault("timestamp", round(time.time(), 3))
            else:
                result = {
                    "status": "calibrated",
                    "reason": str(payload.get("reason", "manual")),
                    "timestamp": round(time.time(), 3),
                }
            await self._send_json(writer, 200, result)
            return

        if path == "/ingest":
            if method != "POST":
                await self._send_json(writer, 405, {"error": "method_not_allowed"})
                return
            try:
                payload = json.loads(body_bytes.decode("utf-8") if body_bytes else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, Mapping):
                await self._send_json(writer, 400, {"error": "json_object_required"})
                return

            if self._on_ingest is not None:
                raw_result = self._on_ingest(payload)
                result = dict(raw_result) if isinstance(raw_result, Mapping) else {}
                result.setdefault("status", "ingested")
                result.setdefault("timestamp", round(time.time(), 3))
            else:
                result = {
                    "status": "ingested",
                    "accepted_keys": sorted(str(k) for k in payload.keys()),
                    "timestamp": round(time.time(), 3),
                }
            await self._send_json(writer, 200, result)
            return

        await self._send_json(writer, 404, {"error": "not_found"})

    @staticmethod
    async def _send_json(
        writer: asyncio.StreamWriter,
        status_code: int,
        payload: Mapping[str, Any],
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        reason = _STATUS_TEXT.get(status_code, "OK")
        header = (
            f"HTTP/1.1 {status_code} {reason}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1")
        writer.write(header + body)
        await writer.drain()
