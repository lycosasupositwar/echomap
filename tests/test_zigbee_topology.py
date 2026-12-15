"""Targeted unit tests for EchoMap Phase 1 Zigbee topology collector."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any, Callable

import pytest

_ZIGBEE_MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "echomap"
    / "zigbee_topology.py"
)
_SPEC = importlib.util.spec_from_file_location("zigbee_topology", _ZIGBEE_MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_zigbee_topology = importlib.util.module_from_spec(_SPEC)
sys.modules["zigbee_topology"] = _zigbee_topology
_SPEC.loader.exec_module(_zigbee_topology)

TopologySnapshot = _zigbee_topology.TopologySnapshot
ZigbeeLink = _zigbee_topology.ZigbeeLink
ZigbeeNode = _zigbee_topology.ZigbeeNode
ZigbeeTopologyCollector = _zigbee_topology.ZigbeeTopologyCollector
async_collect_z2m_topology = _zigbee_topology.async_collect_z2m_topology
async_collect_zha_topology = _zigbee_topology.async_collect_zha_topology
is_mains_router = _zigbee_topology.is_mains_router
parse_z2m_networkmap = _zigbee_topology.parse_z2m_networkmap


@dataclass
class _FakeNeighbor:
    ieee: str
    lqi: Any
    rssi: Any = None


class _FakeZhaDevice:
    def __init__(
        self,
        ieee: str,
        name: str,
        device_type: str,
        power_source: str | None = "Mains",
        nwk: str = "0x0000",
        neighbors: list[Any] | None = None,
    ) -> None:
        self.ieee = ieee
        self.name = name
        self.device_type = device_type
        self.power_source = power_source
        self.nwk = nwk
        self.neighbors = neighbors or []


class _FakeMqttClient:
    def __init__(
        self,
        *,
        response_payload: Any = None,
        auto_respond: bool = True,
    ) -> None:
        self.response_payload = response_payload
        self.auto_respond = auto_respond
        self.subscriptions: dict[str, Callable[[Any], Any]] = {}
        self.published: list[tuple[str, str]] = []
        self.unsubscribed: list[str] = []

    async def subscribe(self, topic: str, callback: Callable[[Any], Any]) -> Callable[[], None]:
        self.subscriptions[topic] = callback

        def _unsub() -> None:
            self.unsubscribed.append(topic)
            self.subscriptions.pop(topic, None)

        return _unsub

    async def publish(self, topic: str, payload: str) -> None:
        self.published.append((topic, payload))
        if self.auto_respond:
            for cb in list(self.subscriptions.values()):
                cb(SimpleNamespace(payload=self.response_payload))


def test_is_mains_router() -> None:
    assert is_mains_router("Coordinator", "Mains") is True
    assert is_mains_router("Router", "Mains (single phase)") is True
    assert is_mains_router("LogicalType.Router", None) is True
    assert is_mains_router("EndDevice", "Mains") is False
    assert is_mains_router("Router", "Battery") is False
    assert is_mains_router(None, "Mains") is False


def test_async_collect_zha_topology_filters_and_extracts_links() -> None:
    coord = _FakeZhaDevice(
        ieee="00:11:22:33:44:55:66:01",
        name="Coordinator",
        device_type="Coordinator",
        power_source="Mains",
        nwk="0x0000",
        neighbors=[
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:02", lqi=210, rssi=-55),
            # Self-link should be ignored
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:01", lqi=255, rssi=-10),
            # EndDevice neighbor should be ignored
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:03", lqi=180, rssi=-62),
            # Out-of-range LQI should be ignored
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:02", lqi=300, rssi=-50),
        ],
    )
    router = _FakeZhaDevice(
        ieee="00:11:22:33:44:55:66:02",
        name="Salon Plug",
        device_type="Router",
        power_source="Mains",
        nwk="0x1234",
        neighbors=[
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:01", lqi=190, rssi=-58),
            # Battery router should not appear in nodes or links
            _FakeNeighbor(ieee="00:11:22:33:44:55:66:04", lqi=150, rssi=-70),
        ],
    )
    end_device = _FakeZhaDevice(
        ieee="00:11:22:33:44:55:66:03",
        name="Door Sensor",
        device_type="EndDevice",
        power_source="Battery",
        nwk="0x5678",
    )
    battery_router = _FakeZhaDevice(
        ieee="00:11:22:33:44:55:66:04",
        name="Weird Battery Node",
        device_type="Router",
        power_source="Battery",
        nwk="0x9999",
    )

    gateway = SimpleNamespace(
        devices={
            coord.ieee: coord,
            router.ieee: router,
            end_device.ieee: end_device,
            battery_router.ieee: battery_router,
        }
    )

    snapshot = asyncio.run(async_collect_zha_topology(gateway))
    assert snapshot.source == "zha"
    assert set(snapshot.nodes.keys()) == {
        "00:11:22:33:44:55:66:01",
        "00:11:22:33:44:55:66:02",
    }
    assert len(snapshot.links) == 2
    assert snapshot.links[0].lqi == 210
    assert snapshot.links[0].rssi == -55.0
    assert snapshot.links[1].lqi == 190


def test_parse_z2m_networkmap_envelope_and_direct_and_malformed() -> None:
    raw_value = {
        "nodes": [
            {
                "ieeeAddr": "0x00124b0000000001",
                "friendlyName": "Coordinator",
                "type": "Coordinator",
                "networkAddress": 0,
                "powerSource": "Mains (single phase)",
            },
            {
                "ieeeAddr": "0x00124b0000000002",
                "friendlyName": "Kitchen Bulb",
                "type": "Router",
                "networkAddress": 4321,
                "powerSource": "Mains (single phase)",
            },
            {
                "ieeeAddr": "0x00124b0000000003",
                "friendlyName": "Window Contact",
                "type": "EndDevice",
                "networkAddress": 8765,
                "powerSource": "Battery",
            },
        ],
        "links": [
            {
                "source": {"ieeeAddr": "0x00124b0000000001", "networkAddress": 0},
                "target": {"ieeeAddr": "0x00124b0000000002", "networkAddress": 4321},
                "lqi": 175,
                "rssi": -61,
            },
            {
                "source": {"ieeeAddr": "0x00124b0000000002", "networkAddress": 4321},
                "target": {"ieeeAddr": "0x00124b0000000003", "networkAddress": 8765},
                "lqi": 140,
            },
            {
                "source": {"ieeeAddr": "0x00124b0000000002", "networkAddress": 4321},
                "target": {"ieeeAddr": "0x00124b0000000002", "networkAddress": 4321},
                "lqi": 255,
            },
            {
                "source": {"ieeeAddr": "0x00124b0000000002", "networkAddress": 4321},
                "target": {"ieeeAddr": "0x00124b0000000001", "networkAddress": 0},
                "lqi": -5,
            },
        ],
    }
    envelope = json.dumps({"data": {"type": "raw", "value": raw_value}, "status": "ok"})

    snap_env = parse_z2m_networkmap(envelope)
    snap_direct = parse_z2m_networkmap(raw_value)

    for snap in (snap_env, snap_direct):
        assert snap.source == "zigbee2mqtt"
        assert set(snap.nodes.keys()) == {"00124b0000000001", "00124b0000000002"}
        assert len(snap.links) == 1
        assert snap.links[0].lqi == 175
        assert snap.links[0].rssi == -61.0

    empty_snap = parse_z2m_networkmap("not-valid-json{{{")
    assert empty_snap.nodes == {}
    assert empty_snap.links == []


def test_async_collect_z2m_topology_success_and_timeout_cleanup() -> None:
    payload = {
        "data": {
            "type": "raw",
            "value": {
                "nodes": [
                    {
                        "ieeeAddr": "0xaa",
                        "friendlyName": "Coord",
                        "type": "Coordinator",
                        "powerSource": "Mains",
                    },
                    {
                        "ieeeAddr": "0xbb",
                        "friendlyName": "Router B",
                        "type": "Router",
                        "powerSource": "Mains",
                    },
                ],
                "links": [
                    {
                        "source": {"ieeeAddr": "0xaa"},
                        "target": {"ieeeAddr": "0xbb"},
                        "lqi": 200,
                    }
                ],
            },
        }
    }
    client = _FakeMqttClient(response_payload=json.dumps(payload), auto_respond=True)
    snap = asyncio.run(async_collect_z2m_topology(client, timeout=1.0))

    assert len(snap.nodes) == 2
    assert len(snap.links) == 1
    assert client.published == [
        ("zigbee2mqtt/bridge/request/networkmap", '{"type": "raw", "routes": false}')
    ]
    assert client.unsubscribed == ["zigbee2mqtt/bridge/response/networkmap"]

    # Timeout case must still clean up subscription in finally
    timeout_client = _FakeMqttClient(auto_respond=False)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(async_collect_z2m_topology(timeout_client, timeout=0.01))
    assert timeout_client.unsubscribed == ["zigbee2mqtt/bridge/response/networkmap"]


def test_topology_snapshot_to_lqi_matrix_symmetrizes_links() -> None:
    snap = TopologySnapshot(
        nodes={
            "a": ZigbeeNode("a", "A", "Coordinator"),
            "b": ZigbeeNode("b", "B", "Router"),
            "c": ZigbeeNode("c", "C", "Router"),
        },
        links=[
            ZigbeeLink("a", "b", lqi=200),
            ZigbeeLink("b", "a", lqi=180),
            ZigbeeLink("b", "c", lqi=120),
        ],
    )
    matrix = snap.to_lqi_matrix()
    assert matrix[("a", "b")] == pytest.approx(190.0)
    assert matrix[("b", "c")] == pytest.approx(120.0)


def test_zigbee_topology_collector_throttling() -> None:
    now = [1000.0]

    class _CountingGateway:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def devices(self) -> dict[str, Any]:
            self.calls += 1
            return {
                "0x01": _FakeZhaDevice("0x01", "Coord", "Coordinator", "Mains"),
            }

    gateway = _CountingGateway()
    collector = ZigbeeTopologyCollector(
        zha_gateway=gateway,
        min_interval_seconds=900.0,
        clock=lambda: now[0],
    )

    first = asyncio.run(collector.async_collect())
    assert gateway.calls == 1

    # Within throttle interval: returns cached snapshot without polling gateway
    now[0] += 60.0
    second = asyncio.run(collector.async_collect())
    assert second is first
    assert gateway.calls == 1

    # Force bypasses throttle
    third = asyncio.run(collector.async_collect(force=True))
    assert gateway.calls == 2
    assert third is not first

    # Past interval polls again
    now[0] += 901.0
    asyncio.run(collector.async_collect())
    assert gateway.calls == 3
