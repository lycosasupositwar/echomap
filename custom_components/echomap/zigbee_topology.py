"""Zigbee LQI/RSSI topology collector for ZHA and Zigbee2MQTT (Phase 1).

Pure Python stdlib + asyncio implementation so it can be unit-tested and
reused by both the Home Assistant integration and the EchoMap engine.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import json
import time
from typing import Any, Awaitable, Callable, Mapping, Protocol

DEFAULT_Z2M_REQUEST_TOPIC = "zigbee2mqtt/bridge/request/networkmap"
DEFAULT_Z2M_RESPONSE_TOPIC = "zigbee2mqtt/bridge/response/networkmap"
DEFAULT_POLL_INTERVAL_SECONDS = 900.0

_ROUTER_TYPES = {"coordinator", "router"}


def _normalize_ieee(value: Any) -> str:
    """Normalize an IEEE/EUI64 address to lowercase colon-free/standard form."""
    if value is None:
        return ""
    text = str(value).strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    return text


def _valid_lqi(value: Any) -> int | None:
    """Validate and coerce an LQI value to int in [0, 255]."""
    if value is None or isinstance(value, bool):
        return None
    try:
        lqi = int(value)
    except (TypeError, ValueError):
        return None
    if 0 <= lqi <= 255:
        return lqi
    return None


def _optional_float(value: Any) -> float | None:
    """Coerce an optional numeric value (such as RSSI) to float."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_mains_router(
    device_type: Any,
    power_source: Any = None,
) -> bool:
    """Return True only for mains-powered routers and coordinators."""
    if device_type is None:
        return False
    dtype = str(device_type).strip().lower()
    # Handle enum representations like "LogicalType.Router"
    if "." in dtype:
        dtype = dtype.rsplit(".", maxsplit=1)[-1]
    if dtype not in _ROUTER_TYPES:
        return False
    if power_source is not None:
        psrc = str(power_source).strip().lower()
        if "battery" in psrc:
            return False
    return True


@dataclass(frozen=True, slots=True)
class ZigbeeNode:
    """A mains-powered Zigbee router or coordinator node."""

    ieee: str
    friendly_name: str
    device_type: str
    nwk: str | None = None
    power_source: str | None = None
    source: str = "unknown"


@dataclass(frozen=True, slots=True)
class ZigbeeLink:
    """A directed LQI/RSSI link between two mains-powered Zigbee nodes."""

    source_ieee: str
    target_ieee: str
    lqi: int
    rssi: float | None = None


@dataclass(slots=True)
class TopologySnapshot:
    """Snapshot of the mains-powered Zigbee router mesh."""

    nodes: dict[str, ZigbeeNode] = field(default_factory=dict)
    links: list[ZigbeeLink] = field(default_factory=list)
    collected_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    source: str = "unknown"

    def to_lqi_matrix(self) -> dict[tuple[str, str], float]:
        """Return a symmetrized LQI matrix keyed by sorted (ieee_a, ieee_b) pairs.

        When both A->B and B->A links exist, their LQI values are averaged.
        When multiple samples exist for the same directed edge, the latest wins.
        """
        directed: dict[tuple[str, str], int] = {}
        for link in self.links:
            if link.source_ieee == link.target_ieee:
                continue
            directed[(link.source_ieee, link.target_ieee)] = link.lqi

        matrix: dict[tuple[str, str], float] = {}
        seen_pairs: set[tuple[str, str]] = set()
        for src, dst in directed:
            pair = (src, dst) if src < dst else (dst, src)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            fwd = directed.get(pair)
            rev = directed.get((pair[1], pair[0]))
            if fwd is not None and rev is not None:
                matrix[pair] = (fwd + rev) / 2.0
            elif fwd is not None:
                matrix[pair] = float(fwd)
            elif rev is not None:
                matrix[pair] = float(rev)
        return matrix


def _extract_zha_device_type(device: Any) -> str | None:
    """Extract logical device type from a ZHA/zigpy device object."""
    for attr in ("device_type", "logical_type"):
        val = getattr(device, attr, None)
        if val is not None:
            return str(getattr(val, "name", val))

    node_desc = getattr(device, "node_desc", None)
    if node_desc is not None:
        logical_type = getattr(node_desc, "logical_type", None)
        if logical_type is not None:
            return str(getattr(logical_type, "name", logical_type))
    return None


def _extract_zha_power_source(device: Any) -> str | None:
    """Extract power source string from a ZHA/zigpy device object."""
    power_source = getattr(device, "power_source", None)
    if power_source is not None:
        return str(getattr(power_source, "name", power_source))
    is_mains = getattr(device, "is_mains_powered", None)
    if is_mains is False:
        return "Battery"
    if is_mains is True:
        return "Mains"
    return None


def _extract_zha_devices_map(zha_gateway: Any) -> Mapping[Any, Any]:
    """Locate the devices mapping on a ZHA gateway or zigpy application."""
    devices = getattr(zha_gateway, "devices", None)
    if isinstance(devices, Mapping):
        return devices
    app = getattr(zha_gateway, "application_controller", None)
    if app is not None:
        app_devices = getattr(app, "devices", None)
        if isinstance(app_devices, Mapping):
            return app_devices
    return {}


async def _maybe_await(result: Any) -> Any:
    """Await result if it is awaitable, otherwise return it directly."""
    if inspect.isawaitable(result):
        return await result
    return result


async def async_collect_zha_topology(zha_gateway: Any) -> TopologySnapshot:
    """Collect mains-powered router nodes and LQI/RSSI links from ZHA."""
    devices_map = _extract_zha_devices_map(zha_gateway)
    nodes: dict[str, ZigbeeNode] = {}
    device_by_ieee: dict[str, Any] = {}

    for key, device in devices_map.items():
        ieee = _normalize_ieee(getattr(device, "ieee", key))
        if not ieee:
            continue
        device_type = _extract_zha_device_type(device)
        power_source = _extract_zha_power_source(device)
        if not is_mains_router(device_type, power_source):
            continue

        friendly_name = str(
            getattr(device, "user_given_name", None)
            or getattr(device, "name", None)
            or ieee
        )
        nwk_raw = getattr(device, "nwk", None)
        nwk = str(nwk_raw) if nwk_raw is not None else None
        nodes[ieee] = ZigbeeNode(
            ieee=ieee,
            friendly_name=friendly_name,
            device_type=str(device_type),
            nwk=nwk,
            power_source=power_source,
            source="zha",
        )
        device_by_ieee[ieee] = device

    links: list[ZigbeeLink] = []

    # Support optional gateway-level topology neighbor table if present.
    topology_obj = getattr(zha_gateway, "topology", None)
    topology_neighbors = (
        getattr(topology_obj, "neighbors", None) if topology_obj is not None else None
    )

    for src_ieee, device in device_by_ieee.items():
        neighbors = getattr(device, "neighbors", None)
        if neighbors is None and isinstance(topology_neighbors, Mapping):
            neighbors = topology_neighbors.get(
                getattr(device, "ieee", src_ieee)
            ) or topology_neighbors.get(src_ieee)
        if callable(neighbors):
            neighbors = await _maybe_await(neighbors())
        if not neighbors:
            continue

        for neighbor in neighbors:
            dst_raw = getattr(neighbor, "ieee", None)
            if dst_raw is None:
                neighbor_dev = getattr(neighbor, "device", None)
                dst_raw = getattr(neighbor_dev, "ieee", None)
            if dst_raw is None and isinstance(neighbor, Mapping):
                dst_raw = neighbor.get("ieee")
            dst_ieee = _normalize_ieee(dst_raw)
            if not dst_ieee or dst_ieee == src_ieee or dst_ieee not in nodes:
                continue

            lqi_raw = (
                neighbor.get("lqi")
                if isinstance(neighbor, Mapping)
                else getattr(neighbor, "lqi", None)
            )
            lqi = _valid_lqi(lqi_raw)
            if lqi is None:
                continue

            rssi_raw = (
                neighbor.get("rssi")
                if isinstance(neighbor, Mapping)
                else getattr(neighbor, "rssi", None)
            )
            links.append(
                ZigbeeLink(
                    source_ieee=src_ieee,
                    target_ieee=dst_ieee,
                    lqi=lqi,
                    rssi=_optional_float(rssi_raw),
                )
            )

    return TopologySnapshot(nodes=nodes, links=links, source="zha")


def _extract_z2m_raw_map(data: Any) -> Mapping[str, Any]:
    """Unwrap Zigbee2MQTT networkmap response envelope into {nodes, links}."""
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except (TypeError, ValueError):
            return {}
    if not isinstance(data, Mapping):
        return {}

    # Standard Z2M bridge envelope: {"data": {"type": "raw", "value": {...}}, "status": "ok"}
    if "data" in data and isinstance(data["data"], Mapping):
        inner = data["data"]
        value = inner.get("value")
        if isinstance(value, Mapping):
            return value
        if "nodes" in inner or "links" in inner:
            return inner

    if "value" in data and isinstance(data["value"], Mapping):
        return data["value"]

    return data


def _extract_z2m_endpoint_ieee(endpoint: Any, nwk_to_ieee: Mapping[str, str]) -> str:
    """Resolve an endpoint reference (dict with ieeeAddr/networkAddress or string)."""
    if isinstance(endpoint, Mapping):
        ieee = _normalize_ieee(endpoint.get("ieeeAddr") or endpoint.get("ieee"))
        if ieee:
            return ieee
        nwk = endpoint.get("networkAddress")
        if nwk is not None:
            return nwk_to_ieee.get(str(nwk), "")
        return ""
    text = _normalize_ieee(endpoint)
    return nwk_to_ieee.get(str(endpoint), text)


def parse_z2m_networkmap(payload: str | bytes | Mapping[str, Any]) -> TopologySnapshot:
    """Parse a Zigbee2MQTT raw networkmap payload into a TopologySnapshot."""
    raw_map = _extract_z2m_raw_map(payload)
    raw_nodes = raw_map.get("nodes") if isinstance(raw_map, Mapping) else None
    raw_links = raw_map.get("links") if isinstance(raw_map, Mapping) else None

    if not isinstance(raw_nodes, list):
        raw_nodes = []
    if not isinstance(raw_links, list):
        raw_links = []

    nodes: dict[str, ZigbeeNode] = {}
    nwk_to_ieee: dict[str, str] = {}

    for entry in raw_nodes:
        if not isinstance(entry, Mapping):
            continue
        ieee = _normalize_ieee(entry.get("ieeeAddr") or entry.get("ieee"))
        if not ieee:
            continue
        nwk_raw = entry.get("networkAddress")
        if nwk_raw is not None:
            nwk_to_ieee[str(nwk_raw)] = ieee

        device_type = entry.get("type")
        power_source = entry.get("powerSource")
        if not is_mains_router(device_type, power_source):
            continue

        friendly_name = str(entry.get("friendlyName") or ieee)
        nodes[ieee] = ZigbeeNode(
            ieee=ieee,
            friendly_name=friendly_name,
            device_type=str(device_type),
            nwk=str(nwk_raw) if nwk_raw is not None else None,
            power_source=str(power_source) if power_source is not None else None,
            source="zigbee2mqtt",
        )

    links: list[ZigbeeLink] = []
    for entry in raw_links:
        if not isinstance(entry, Mapping):
            continue
        src_ieee = _extract_z2m_endpoint_ieee(entry.get("source"), nwk_to_ieee)
        dst_ieee = _extract_z2m_endpoint_ieee(entry.get("target"), nwk_to_ieee)
        if not src_ieee or not dst_ieee or src_ieee == dst_ieee:
            continue
        if src_ieee not in nodes or dst_ieee not in nodes:
            continue

        lqi = _valid_lqi(entry.get("lqi") or entry.get("linkquality"))
        if lqi is None:
            continue

        rssi = _optional_float(entry.get("rssi"))
        links.append(
            ZigbeeLink(
                source_ieee=src_ieee,
                target_ieee=dst_ieee,
                lqi=lqi,
                rssi=rssi,
            )
        )

    return TopologySnapshot(nodes=nodes, links=links, source="zigbee2mqtt")


class MqttClientProtocol(Protocol):
    """Minimal async/sync MQTT client interface used for Z2M collection."""

    def subscribe(
        self, topic: str, callback: Callable[[Any], Any]
    ) -> Any | Awaitable[Any]: ...

    def publish(self, topic: str, payload: str) -> Any | Awaitable[Any]: ...


def _extract_mqtt_payload(message: Any) -> Any:
    """Extract raw payload from either an MQTT message object or direct payload."""
    if hasattr(message, "payload"):
        return message.payload
    return message


async def async_collect_z2m_topology(
    mqtt_client: MqttClientProtocol,
    *,
    request_topic: str = DEFAULT_Z2M_REQUEST_TOPIC,
    response_topic: str = DEFAULT_Z2M_RESPONSE_TOPIC,
    timeout: float = 30.0,
) -> TopologySnapshot:
    """Request a raw networkmap from Zigbee2MQTT over MQTT and parse it."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def _on_message(msg: Any) -> None:
        if not future.done():
            future.set_result(_extract_mqtt_payload(msg))

    sub_result = await _maybe_await(mqtt_client.subscribe(response_topic, _on_message))
    try:
        request_payload = json.dumps({"type": "raw", "routes": False})
        await _maybe_await(mqtt_client.publish(request_topic, request_payload))
        raw_payload = await asyncio.wait_for(future, timeout=timeout)
        return parse_z2m_networkmap(raw_payload)
    finally:
        if callable(sub_result):
            await _maybe_await(sub_result())
        elif hasattr(mqtt_client, "unsubscribe"):
            await _maybe_await(mqtt_client.unsubscribe(response_topic))


class ZigbeeTopologyCollector:
    """Coordinates throttled LQI topology collection across ZHA and Zigbee2MQTT."""

    def __init__(
        self,
        *,
        zha_gateway: Any = None,
        mqtt_client: MqttClientProtocol | None = None,
        min_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._zha_gateway = zha_gateway
        self._mqtt_client = mqtt_client
        self._min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._clock = clock
        self._last_collected_at: float | None = None
        self._last_snapshot: TopologySnapshot | None = None

    @property
    def last_snapshot(self) -> TopologySnapshot | None:
        """Return the most recently collected snapshot, if any."""
        return self._last_snapshot

    async def async_collect(self, *, force: bool = False) -> TopologySnapshot:
        """Collect topology from configured backends while respecting throttling."""
        now = self._clock()
        if (
            not force
            and self._last_snapshot is not None
            and self._last_collected_at is not None
            and (now - self._last_collected_at) < self._min_interval_seconds
        ):
            return self._last_snapshot

        nodes: dict[str, ZigbeeNode] = {}
        links: list[ZigbeeLink] = []
        sources: list[str] = []

        if self._zha_gateway is not None:
            zha_snap = await async_collect_zha_topology(self._zha_gateway)
            nodes.update(zha_snap.nodes)
            links.extend(zha_snap.links)
            sources.append("zha")

        if self._mqtt_client is not None:
            z2m_snap = await async_collect_z2m_topology(self._mqtt_client)
            nodes.update(z2m_snap.nodes)
            links.extend(z2m_snap.links)
            sources.append("zigbee2mqtt")

        snapshot = TopologySnapshot(
            nodes=nodes,
            links=links,
            source="+".join(sources) if sources else "none",
        )
        self._last_snapshot = snapshot
        self._last_collected_at = now
        return snapshot
