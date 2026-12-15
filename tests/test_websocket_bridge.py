"""Targeted unit tests for EchoMap Phase 4 Lot 1 (HTTP server, demo mode, WS bridge)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import types
from typing import Any
from urllib import error as urllib_error, request as urllib_request

import pytest

from echomap_engine.engine import DemoScenarioSimulator
from echomap_engine.server import EchoMapEngineServer

_CC_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "echomap"
)


def _load_integration_submodules() -> tuple[Any, Any, Any]:
    """Load const, hub, and websocket_api without requiring Home Assistant."""
    pkg_name = "_echomap_cc_test"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(_CC_DIR)]  # type: ignore[attr-defined]
        sys.modules[pkg_name] = pkg

    loaded: dict[str, Any] = {}
    for mod_name in ("const", "hub", "websocket_api"):
        full_name = f"{pkg_name}.{mod_name}"
        if full_name in sys.modules:
            loaded[mod_name] = sys.modules[full_name]
            continue
        spec = importlib.util.spec_from_file_location(
            full_name, _CC_DIR / f"{mod_name}.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = module
        spec.loader.exec_module(module)
        loaded[mod_name] = module

    return loaded["const"], loaded["hub"], loaded["websocket_api"]


_const, _hub_mod, _ws_mod = _load_integration_submodules()
DOMAIN = _const.DOMAIN
DATA_HUB = _const.DATA_HUB
EchoMapHub = _hub_mod.EchoMapHub
ws_subscribe_map = _ws_mod.ws_subscribe_map
ws_save_layout = _ws_mod.ws_save_layout
async_register_websocket_commands = _ws_mod.async_register_websocket_commands


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}


class _FakeConnection:
    def __init__(self, *, is_admin: bool = True) -> None:
        self.user = types.SimpleNamespace(is_admin=is_admin)
        self.subscriptions: dict[int, Any] = {}
        self.messages: list[tuple[str, Any]] = []

    def send_result(self, msg_id: int, payload: Any = None) -> None:
        self.messages.append(("result", {"id": msg_id, "result": payload}))

    def send_error(self, msg_id: int, code: str, message: str) -> None:
        self.messages.append(
            ("error", {"id": msg_id, "error": {"code": code, "message": message}})
        )

    def send_message(self, message: dict[str, Any]) -> None:
        self.messages.append(("message", message))


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, dict[str, Any]]:
    data = raw_body
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib_request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=2.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib_error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


def test_demo_simulator_produces_valid_moving_snapshots() -> None:
    sim = DemoScenarioSimulator(num_targets=2, tick_hz=4.0, seed=42)
    snapshots = [sim.next_snapshot(timestamp=100.0 + idx * 0.25) for idx in range(6)]

    first, last = snapshots[0], snapshots[-1]
    assert set(last.keys()) == {
        "timestamp",
        "bounds",
        "floors",
        "stairs",
        "node_floor_overrides",
        "unassigned_nodes",
        "nodes",
        "rooms",
        "inferred_walls",
        "targets",
        "known_people",
        "entry_door_sensors",
        "house_occupancy_status",
    }
    assert len(last["floors"]) == 3
    assert len(last["stairs"]) == 2
    assert len(last["rooms"]) == 5
    assert len(last["inferred_walls"]) == 2
    assert 1 <= len(last["targets"]) <= 2

    for target in last["targets"]:
        assert set(target.keys()) == {
            "id",
            "x",
            "y",
            "z",
            "floor_id",
            "accuracy_m",
            "state",
            "area_id",
            "trail",
            "detected_by",
            "primary_sensor",
            "display_name",
            "identity_id",
            "identity_source",
        }
        assert target["state"] in {"moving", "static"}
        assert len(target["trail"]) >= 2
        assert isinstance(target["detected_by"], list)
        assert len(target["detected_by"]) >= 1
        assert target["primary_sensor"] in target["detected_by"]

    # Target positions evolve smoothly across ticks.
    p1_first = first["targets"][0]
    p1_last = next(t for t in last["targets"] if t["id"] == p1_first["id"])
    assert (p1_first["x"], p1_first["y"]) != (p1_last["x"], p1_last["y"])


def test_engine_http_server_health_snapshot_and_layout_persistence(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        layout_path = tmp_path / "layout_overrides.json"
        sim = DemoScenarioSimulator(num_targets=2, seed=42)
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            snapshot_provider=sim.next_snapshot,
            layout_path=layout_path,
        )
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"
        try:
            status, health = await asyncio.to_thread(_http_json, f"{base_url}/health")
            assert status == 200
            assert health["status"] == "ok"
            assert health["has_layout_overrides"] is False

            status, snap = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert status == 200
            assert len(snap["rooms"]) == 5
            assert len(snap["targets"]) >= 1

            custom_layout = {
                "inferred_walls": [
                    {
                        "from": [6.2, 0.0],
                        "to": [6.2, 4.8],
                        "attenuation_db": 22.0,
                        "type": "load_bearing",
                    }
                ],
                "nodes": [{"id": "esp_custom", "x": 1.2, "y": 3.4}],
            }
            status, saved_resp = await asyncio.to_thread(
                _http_json,
                f"{base_url}/layout",
                method="POST",
                payload=custom_layout,
            )
            assert status == 200
            assert saved_resp["status"] == "saved"
            assert layout_path.exists()
            assert json.loads(layout_path.read_text(encoding="utf-8")) == custom_layout

            status, snap_after = await asyncio.to_thread(
                _http_json, f"{base_url}/snapshot"
            )
            assert status == 200
            assert snap_after["inferred_walls"] == custom_layout["inferred_walls"]
            assert snap_after["nodes"] == custom_layout["nodes"]

            status, bad_resp = await asyncio.to_thread(
                _http_json,
                f"{base_url}/layout",
                method="POST",
                raw_body=b"{invalid-json",
            )
            assert status == 400
            assert bad_resp["error"] == "invalid_json"
        finally:
            await server.stop()

    asyncio.run(_run())


def test_websocket_subscribe_map_streams_from_engine_and_cleans_up(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        sim = DemoScenarioSimulator(num_targets=1, seed=42)
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            snapshot_provider=sim.next_snapshot,
            layout_path=tmp_path / "layout.json",
        )
        await server.start()
        try:
            hass = _FakeHass()
            hub = EchoMapHub(
                hass,
                engine_url=f"http://127.0.0.1:{server.bound_port}",
                poll_interval_s=0.05,
                layout_storage_path=tmp_path / "ha_layout.json",
            )
            hass.data[DOMAIN] = {DATA_HUB: hub}
            await async_register_websocket_commands(hass)
            assert len(hass.data["_ws_commands"]) == 2

            conn = _FakeConnection(is_admin=False)
            await ws_subscribe_map(
                hass, conn, {"id": 1, "type": "echomap/subscribe_map"}
            )
            assert 1 in conn.subscriptions
            assert conn.messages[0][0] == "result"

            await asyncio.sleep(0.18)
            events = [payload for kind, payload in conn.messages if kind == "message"]
            assert len(events) >= 2
            for evt in events:
                assert evt["id"] == 1
                assert evt["type"] == "event"
                assert set(evt["event"].keys()) == {
                    "timestamp",
                    "bounds",
                    "floors",
                    "stairs",
                    "node_floor_overrides",
                    "unassigned_nodes",
                    "nodes",
                    "rooms",
                    "inferred_walls",
                    "targets",
                    "known_people",
                    "entry_door_sensors",
                    "house_occupancy_status",
                }

            # Unsubscribing cleans up the polling task.
            conn.subscriptions[1]()
            count_at_unsub = len(conn.messages)
            await asyncio.sleep(0.12)
            assert len(conn.messages) == count_at_unsub
            await hub.async_stop()
        finally:
            await server.stop()

    asyncio.run(_run())


def test_websocket_save_layout_admin_only_and_fallback_storage(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        engine_layout_path = tmp_path / "engine_layout.json"
        ha_layout_path = tmp_path / "ha_layout.json"
        sim = DemoScenarioSimulator(num_targets=1, seed=42)
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            snapshot_provider=sim.next_snapshot,
            layout_path=engine_layout_path,
        )
        await server.start()
        try:
            hass = _FakeHass()
            hub = EchoMapHub(
                hass,
                engine_url=f"http://127.0.0.1:{server.bound_port}",
                poll_interval_s=0.25,
                layout_storage_path=ha_layout_path,
            )
            hass.data[DOMAIN] = {DATA_HUB: hub}

            payload_walls = [
                {
                    "from": [6.2, 0.0],
                    "to": [6.2, 4.2],
                    "attenuation_db": 16.0,
                    "type": "partition",
                }
            ]

            # Non-admin must be rejected cleanly.
            non_admin_conn = _FakeConnection(is_admin=False)
            await ws_save_layout(
                hass,
                non_admin_conn,
                {
                    "id": 7,
                    "type": "echomap/save_layout",
                    "inferred_walls": payload_walls,
                },
            )
            assert non_admin_conn.messages == [
                (
                    "error",
                    {
                        "id": 7,
                        "error": {
                            "code": "unauthorized",
                            "message": "Admin privileges required",
                        },
                    },
                )
            ]
            assert not engine_layout_path.exists()

            # Admin persists to both Add-on HTTP /layout and local HA storage.
            admin_conn = _FakeConnection(is_admin=True)
            await ws_save_layout(
                hass,
                admin_conn,
                {
                    "id": 8,
                    "type": "echomap/save_layout",
                    "inferred_walls": payload_walls,
                },
            )
            assert admin_conn.messages[0][0] == "result"
            res = admin_conn.messages[0][1]["result"]
            assert res["saved"] is True
            assert res["synced_to_engine"] is True
            assert res["layout"]["inferred_walls"] == payload_walls
            assert json.loads(engine_layout_path.read_text(encoding="utf-8")) == {
                "inferred_walls": payload_walls
            }
            assert json.loads(ha_layout_path.read_text(encoding="utf-8")) == {
                "inferred_walls": payload_walls
            }
        finally:
            await server.stop()

        # Even if engine is offline, local HA storage fallback succeeds.
        offline_conn = _FakeConnection(is_admin=True)
        fallback_walls = [
            {
                "from": [1.0, 0.0],
                "to": [1.0, 4.0],
                "attenuation_db": 12.0,
                "type": "partition",
            }
        ]
        await ws_save_layout(
            hass,
            offline_conn,
            {
                "id": 9,
                "type": "echomap/save_layout",
                "inferred_walls": fallback_walls,
            },
        )
        res_offline = offline_conn.messages[0][1]["result"]
        assert res_offline["saved"] is True
        assert res_offline["synced_to_engine"] is False
        assert json.loads(ha_layout_path.read_text(encoding="utf-8")) == {
            "inferred_walls": fallback_walls
        }

    asyncio.run(_run())
