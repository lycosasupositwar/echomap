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
import logging
import time
from typing import Any, Awaitable, Callable, Iterable, Mapping, Protocol

try:
    from homeassistant.components import mqtt as ha_mqtt
except ImportError:  # pragma: no cover - optional in standalone unit tests
    ha_mqtt = None  # type: ignore[assignment]

try:
    from homeassistant.helpers import device_registry as dr, entity_registry as er
except ImportError:  # pragma: no cover - optional in standalone unit tests
    dr = None  # type: ignore[assignment]
    er = None  # type: ignore[assignment]

DEFAULT_Z2M_BASE_TOPIC = "zigbee2mqtt"
DEFAULT_Z2M_REQUEST_TOPIC = "zigbee2mqtt/bridge/request/networkmap"
DEFAULT_Z2M_RESPONSE_TOPIC = "zigbee2mqtt/bridge/response/networkmap"
DEFAULT_POLL_INTERVAL_SECONDS = 900.0

_LOGGER = logging.getLogger(__name__)
_ROUTER_TYPES = {"coordinator", "router"}
_LQI_ENTITY_SUFFIXES = (
    "_linkquality",
    "_lqi",
    "_active_power",
    "_apparent_power",
    "_reactive_power",
    "_power",
    "_current",
    "_energy",
    "_voltage",
    "_switch",
    "_outlet",
)


def z2m_topics(base_topic: str = DEFAULT_Z2M_BASE_TOPIC) -> tuple[str, str]:
    """Return (request_topic, response_topic) for a Zigbee2MQTT base topic."""
    clean = str(base_topic or DEFAULT_Z2M_BASE_TOPIC).strip().strip("/") or DEFAULT_Z2M_BASE_TOPIC
    return (
        f"{clean}/bridge/request/networkmap",
        f"{clean}/bridge/response/networkmap",
    )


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


def _clean_entity_device_name(entity_id: str) -> str:
    raw = str(entity_id or "").strip()
    object_id = raw.split(".", 1)[1] if "." in raw else raw
    low_obj = object_id.lower()
    for suffix in _LQI_ENTITY_SUFFIXES:
        if lower_match := (low_obj.endswith(suffix) and len(object_id) > len(suffix)):
            return object_id[: len(object_id) - len(suffix)]
    return object_id


def _device_name_from_hass(hass: Any, entity_id: str) -> str | None:
    if hass is None or er is None or dr is None:
        return None
    try:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
    except Exception:
        return None
    if ent_reg is None or dev_reg is None:
        return None
    entities = getattr(ent_reg, "entities", None)
    entry = entities.get(entity_id) if isinstance(entities, Mapping) else None
    if entry is None:
        async_get_ent = getattr(ent_reg, "async_get", None)
        if callable(async_get_ent):
            entry = async_get_ent(entity_id)
    if entry is None:
        return None
    device_id = getattr(entry, "device_id", None)
    if not device_id:
        return None
    async_get_dev = getattr(dev_reg, "async_get", None)
    device = (
        async_get_dev(device_id)
        if callable(async_get_dev)
        else (getattr(dev_reg, "devices", {}) or {}).get(device_id)
    )
    if device is None:
        return None
    raw_name = getattr(device, "name_by_user", None) or getattr(device, "name", None)
    cleaned = str(raw_name).strip() if raw_name is not None else ""
    return cleaned or None


def collect_z2m_linkquality_fallback(
    hass: Any,
    known_nodes: Iterable[Mapping[str, Any]] | None = None,
) -> TopologySnapshot:
    """Fallback LQI topology builder from HA Z2M entity linkquality states/attributes."""
    states = getattr(hass, "states", None)
    async_all = getattr(states, "async_all", None)
    if not callable(async_all):
        return TopologySnapshot(nodes={}, links=[], source="zigbee2mqtt")

    try:
        all_states = list(async_all() or ())
    except Exception:
        all_states = []

    node_by_entity: dict[str, Mapping[str, Any]] = {}
    node_by_lower_name: dict[str, Mapping[str, Any]] = {}
    for node in known_nodes or ():
        if not isinstance(node, Mapping):
            continue
        nid = str(node.get("id") or node.get("name") or "").strip()
        if not nid:
            continue
        node_by_lower_name[nid.lower()] = node
        if node.get("name"):
            node_by_lower_name[str(node["name"]).strip().lower()] = node
        if node.get("entity_id"):
            node_by_entity[str(node["entity_id"]).strip().lower()] = node
        for eid in node.get("entity_ids") or ():
            if eid:
                node_by_entity[str(eid).strip().lower()] = node

    lqi_by_name: dict[str, int] = {}
    for state_obj in all_states:
        eid = str(getattr(state_obj, "entity_id", "") or "").strip()
        if not eid or eid.startswith("binary_sensor."):
            continue
        attrs = getattr(state_obj, "attributes", None)
        attrs_map: Mapping[str, Any] = attrs if isinstance(attrs, Mapping) else {}
        low_eid = eid.lower()
        if any(
            kw in low_eid
            for kw in (
                "nspanel",
                "ns_panel",
                "zigbee2mqtt_bridge",
                "permit_join",
                "z2m_bridge",
            )
        ):
            continue

        is_lqi_sensor = (
            low_eid.endswith("_linkquality")
            or low_eid.endswith("_lqi")
            or str(attrs_map.get("unit_of_measurement") or "").strip().lower() == "lqi"
        )
        matched_node = node_by_entity.get(low_eid)
        device_name = (
            str(matched_node["id"])
            if matched_node is not None
            else (_device_name_from_hass(hass, eid) or _clean_entity_device_name(eid))
        )
        if matched_node is None and device_name.lower() in node_by_lower_name:
            matched_node = node_by_lower_name[device_name.lower()]
            device_name = str(matched_node["id"])

        lqi_val: int | None = None
        if "linkquality" in attrs_map:
            lqi_val = _valid_lqi(attrs_map.get("linkquality"))
        elif is_lqi_sensor:
            lqi_val = _valid_lqi(getattr(state_obj, "state", None))

        if lqi_val is None:
            continue
        if matched_node is None and not (
            eid.startswith(("switch.", "light."))
            or low_eid.endswith(("_power", "_linkquality", "_lqi"))
        ):
            continue
        if device_name and device_name not in lqi_by_name:
            lqi_by_name[device_name] = lqi_val

    if len(lqi_by_name) < 2:
        return TopologySnapshot(nodes={}, links=[], source="zigbee2mqtt")

    nodes: dict[str, ZigbeeNode] = {
        name: ZigbeeNode(
            ieee=name,
            friendly_name=name,
            device_type="Router",
            power_source="Mains",
            source="zigbee2mqtt",
        )
        for name in sorted(lqi_by_name)
    }
    links: list[ZigbeeLink] = []
    ordered_names = sorted(lqi_by_name)
    for idx, src_name in enumerate(ordered_names):
        for dst_name in ordered_names[idx + 1 :]:
            la = lqi_by_name[src_name]
            lb = lqi_by_name[dst_name]
            if la + lb <= 0:
                pair_lqi = 0
            else:
                pair_lqi = max(1, min(255, int(round((2.0 * la * lb) / (la + lb)))))
            links.append(ZigbeeLink(source_ieee=src_name, target_ieee=dst_name, lqi=pair_lqi))

    return TopologySnapshot(nodes=nodes, links=links, source="zigbee2mqtt")


def resolve_lqi_matrix_by_device_name(
    snapshot: TopologySnapshot,
    known_nodes: Iterable[Mapping[str, Any]] | None = None,
    hass: Any = None,
) -> dict[tuple[str, str], float]:
    """Resolve IEEE/raw LQI matrix keys to clean HA device names when known."""
    raw_matrix = snapshot.to_lqi_matrix()
    if not raw_matrix:
        return {}

    name_by_ieee: dict[str, str] = {}
    name_by_lower: dict[str, str] = {}

    for node in known_nodes or ():
        if not isinstance(node, Mapping):
            continue
        nid = str(node.get("id") or node.get("name") or "").strip()
        if not nid:
            continue
        name_by_lower[nid.lower()] = nid
        if node.get("name"):
            name_by_lower[str(node["name"]).strip().lower()] = nid
        ieee = _normalize_ieee(node.get("ieee"))
        if ieee:
            name_by_ieee[ieee] = nid

    if hass is not None and dr is not None:
        try:
            dev_reg = dr.async_get(hass)
        except Exception:
            dev_reg = None
        devices = getattr(dev_reg, "devices", None) if dev_reg is not None else None
        if isinstance(devices, Mapping):
            for dev in devices.values():
                raw_name = getattr(dev, "name_by_user", None) or getattr(dev, "name", None)
                clean_name = str(raw_name).strip() if raw_name is not None else ""
                if not clean_name:
                    continue
                name_by_lower.setdefault(clean_name.lower(), clean_name)
                for ident in getattr(dev, "identifiers", ()) or ():
                    if isinstance(ident, (tuple, list)):
                        for part in ident:
                            norm = _normalize_ieee(part)
                            if len(norm) >= 12 and all(c in "0123456789abcdef:" for c in norm):
                                name_by_ieee.setdefault(norm, clean_name)

    def _resolve_endpoint(ep_key: str) -> str:
        norm_ep = _normalize_ieee(ep_key)
        if norm_ep in name_by_ieee:
            return name_by_ieee[norm_ep]
        zb_node = snapshot.nodes.get(ep_key) or snapshot.nodes.get(norm_ep)
        if zb_node is not None:
            zb_ieee = _normalize_ieee(zb_node.ieee)
            if zb_ieee in name_by_ieee:
                return name_by_ieee[zb_ieee]
            friendly = str(zb_node.friendly_name or "").strip()
            if friendly.lower() in name_by_lower:
                return name_by_lower[friendly.lower()]
            if (
                friendly
                and (
                    str(zb_node.source).startswith("zigbee2mqtt")
                    or "zigbee2mqtt" in str(snapshot.source)
                )
            ):
                return friendly
        if ep_key.lower() in name_by_lower:
            return name_by_lower[ep_key.lower()]
        return ep_key

    grouped: dict[tuple[str, str], list[float]] = {}
    for (src, dst), val in raw_matrix.items():
        name_a = _resolve_endpoint(src)
        name_b = _resolve_endpoint(dst)
        if not name_a or not name_b or name_a == name_b:
            continue
        pair = (name_a, name_b) if name_a < name_b else (name_b, name_a)
        grouped.setdefault(pair, []).append(float(val))

    return {pair: sum(vals) / len(vals) for pair, vals in grouped.items()}


class ZigbeeTopologyCollector:
    """Coordinates throttled LQI topology collection across ZHA and Zigbee2MQTT."""

    def __init__(
        self,
        *,
        hass: Any = None,
        zha_gateway: Any = None,
        mqtt_client: MqttClientProtocol | None = None,
        z2m_base_topic: str = DEFAULT_Z2M_BASE_TOPIC,
        min_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        known_nodes_provider: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
        on_snapshot: Callable[[TopologySnapshot], Any] | None = None,
    ) -> None:
        self._hass = hass
        self._zha_gateway = zha_gateway
        self._mqtt_client = mqtt_client
        self._z2m_request_topic, self._z2m_response_topic = z2m_topics(z2m_base_topic)
        self._min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._clock = clock
        self._known_nodes_provider = known_nodes_provider
        self._on_snapshot = on_snapshot
        self._last_collected_at: float | None = None
        self._last_snapshot: TopologySnapshot | None = None
        self._z2m_async_snapshot: TopologySnapshot | None = None
        self._mqtt_unsub: Callable[[], Any] | None = None

    @property
    def last_snapshot(self) -> TopologySnapshot | None:
        """Return the most recently collected snapshot, if any."""
        return self._last_snapshot

    def _get_known_nodes(self) -> Iterable[Mapping[str, Any]]:
        if callable(self._known_nodes_provider):
            try:
                return self._known_nodes_provider() or ()
            except Exception:
                return ()
        return ()

    def _handle_z2m_networkmap_message(self, message: Any) -> None:
        payload = _extract_mqtt_payload(message)
        snap = parse_z2m_networkmap(payload)
        if not snap.nodes and not snap.links:
            return
        self._z2m_async_snapshot = snap
        self._last_snapshot = snap
        if callable(self._on_snapshot):
            try:
                res = self._on_snapshot(snap)
                if inspect.isawaitable(res):
                    try:
                        asyncio.get_running_loop().create_task(res)
                    except RuntimeError:
                        pass
            except Exception as err:  # pragma: no cover - callback isolation
                _LOGGER.debug("Z2M snapshot callback failed: %s", err)

    async def async_start(self) -> Callable[[], None]:
        """Subscribe non-blockingly to Z2M bridge/response/networkmap via HA MQTT."""
        if self._mqtt_unsub is not None:
            return self.stop

        if self._hass is not None:
            sub_fn = None
            if ha_mqtt is not None and callable(getattr(ha_mqtt, "async_subscribe", None)):
                sub_fn = ha_mqtt.async_subscribe
            if sub_fn is not None:
                try:
                    unsub = await sub_fn(
                        self._hass,
                        self._z2m_response_topic,
                        self._handle_z2m_networkmap_message,
                    )
                    if callable(unsub):
                        self._mqtt_unsub = unsub
                        return self.stop
                except Exception as err:
                    _LOGGER.debug("HA MQTT subscribe failed: %s", err)

            mqtt_data = (
                self._hass.data.get("mqtt")
                if isinstance(getattr(self._hass, "data", None), Mapping)
                else None
            )
            data_sub = (
                mqtt_data.get("async_subscribe")
                if isinstance(mqtt_data, Mapping)
                else getattr(mqtt_data, "async_subscribe", None)
            )
            if callable(data_sub):
                try:
                    unsub = await _maybe_await(
                        data_sub(self._z2m_response_topic, self._handle_z2m_networkmap_message)
                    )
                    if callable(unsub):
                        self._mqtt_unsub = unsub
                        return self.stop
                except Exception as err:
                    _LOGGER.debug("MQTT data subscribe failed: %s", err)

        return self.stop

    def stop(self) -> None:
        """Unsubscribe from Z2M MQTT response topic cleanly."""
        if callable(self._mqtt_unsub):
            try:
                res = self._mqtt_unsub()
                if inspect.isawaitable(res):
                    try:
                        asyncio.get_running_loop().create_task(res)
                    except RuntimeError:
                        pass
            except Exception:
                pass
        self._mqtt_unsub = None

    async def async_request_z2m_networkmap(self) -> bool:
        """Publish a non-blocking networkmap request to Zigbee2MQTT via HA MQTT."""
        if self._hass is None:
            return False
        payload = json.dumps({"type": "raw", "routes": False})
        if ha_mqtt is not None and callable(getattr(ha_mqtt, "async_publish", None)):
            try:
                await ha_mqtt.async_publish(self._hass, self._z2m_request_topic, payload)
                return True
            except Exception as err:
                _LOGGER.debug("HA MQTT async_publish failed: %s", err)

        services = getattr(self._hass, "services", None)
        async_call = getattr(services, "async_call", None)
        if callable(async_call):
            try:
                await _maybe_await(
                    async_call(
                        "mqtt",
                        "publish",
                        {"topic": self._z2m_request_topic, "payload": payload},
                    )
                )
                return True
            except Exception as err:
                _LOGGER.debug("HA mqtt.publish service call failed: %s", err)
        return False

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
            z2m_snap = await async_collect_z2m_topology(
                self._mqtt_client,
                request_topic=self._z2m_request_topic,
                response_topic=self._z2m_response_topic,
            )
            nodes.update(z2m_snap.nodes)
            links.extend(z2m_snap.links)
            sources.append("zigbee2mqtt")
        elif self._hass is not None:
            await self.async_request_z2m_networkmap()
            if self._z2m_async_snapshot is not None and (
                self._z2m_async_snapshot.nodes or self._z2m_async_snapshot.links
            ):
                nodes.update(self._z2m_async_snapshot.nodes)
                links.extend(self._z2m_async_snapshot.links)
                sources.append("zigbee2mqtt")
            else:
                fb_snap = collect_z2m_linkquality_fallback(
                    self._hass,
                    known_nodes=self._get_known_nodes(),
                )
                if fb_snap.nodes or fb_snap.links:
                    nodes.update(fb_snap.nodes)
                    links.extend(fb_snap.links)
                    sources.append("zigbee2mqtt")

        snapshot = TopologySnapshot(
            nodes=nodes,
            links=links,
            source="+".join(sources) if sources else "none",
        )
        self._last_snapshot = snapshot
        self._last_collected_at = now
        return snapshot
