"""Unit tests for EchoMap HA auto-discovery, hot entity creation, and DeviceInfo."""

from __future__ import annotations

import asyncio
from pathlib import Path
import types
from typing import Any

import pytest

from custom_components.echomap import async_setup_entry, async_unload_entry, discovery
from custom_components.echomap.binary_sensor import (
    EchoMapEngineConnectedBinarySensor,
    EchoMapRoomOccupancySensor,
    async_setup_entry as async_setup_binary_sensors,
)
from custom_components.echomap.button import EchoMapCalibrateButton
from custom_components.echomap.config_flow import EchoMapOptionsFlow
from custom_components.echomap.const import (
    CONF_AUTO_DISCOVER,
    CONF_CSI_SENSORS,
    CONF_DETERMINISTIC_ENTITIES,
    CONF_ENGINE_URL,
    CONF_EXCLUDED_ENTITIES,
    CONF_POLL_INTERVAL,
    CONF_ROOM_ENTITIES,
    DATA_ENTRIES,
    DATA_HUB,
    DOMAIN,
    PLATFORMS,
)
from custom_components.echomap.device_tracker import (
    EchoMapTargetTracker,
    async_setup_entry as async_setup_device_trackers,
)
from custom_components.echomap.discovery import (
    async_discover_ha_context,
    deduplicate_nodes_with_zigbee,
    merge_discovery_with_options,
)
from custom_components.echomap.hub import EchoMapHub
from custom_components.echomap.sensor import (
    EchoMapDoorsCountSensor,
    EchoMapEngineModeSensor,
    EchoMapNodesCountSensor,
    EchoMapUnassignedNodesCountSensor,
    async_setup_entry as async_setup_sensors,
)
from custom_components.echomap.zigbee_topology import TopologySnapshot, ZigbeeLink, ZigbeeNode
from echomap_engine.server import EchoMapEngineServer


class _FakeState:
    def __init__(
        self,
        entity_id: str,
        state: str,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = dict(attributes or {})


class _FakeStatesManager:
    def __init__(self, states: list[_FakeState] | None = None) -> None:
        self._states: dict[str, _FakeState] = {s.entity_id: s for s in (states or [])}

    def add(self, state: _FakeState) -> None:
        self._states[state.entity_id] = state

    def get(self, entity_id: str) -> _FakeState | None:
        return self._states.get(entity_id)

    def async_all(self, domain_filter: str | None = None) -> list[_FakeState]:
        if domain_filter:
            prefix = f"{domain_filter}."
            return [s for eid, s in self._states.items() if eid.startswith(prefix)]
        return list(self._states.values())


class _FakeBus:
    def __init__(self) -> None:
        self.listeners: dict[str, list[Any]] = {}
        self.fired: list[tuple[str, dict[str, Any]]] = []

    def async_listen(self, event_type: str, listener: Any) -> Any:
        bucket = self.listeners.setdefault(event_type, [])
        bucket.append(listener)

        def _unsub() -> None:
            if listener in bucket:
                bucket.remove(listener)

        return _unsub

    def async_listen_once(self, event_type: str, listener: Any) -> Any:
        return self.async_listen(event_type, listener)

    def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
        data = dict(event_data or {})
        self.fired.append((event_type, data))
        event = types.SimpleNamespace(event_type=event_type, data=data)
        for listener in list(self.listeners.get(event_type, [])):
            listener(event)


class _FakeAreaRegistry:
    def __init__(self, areas: list[tuple[str, str]]) -> None:
        self._areas = {
            aid: types.SimpleNamespace(id=aid, name=name) for aid, name in areas
        }

    def async_list_areas(self) -> list[Any]:
        return list(self._areas.values())


class _FakeDeviceRegistry:
    def __init__(self, devices: dict[str, str | None]) -> None:
        self.devices = {
            did: types.SimpleNamespace(id=did, area_id=area_id)
            for did, area_id in devices.items()
        }

    def async_get(self, device_id: str) -> Any:
        return self.devices.get(device_id)


class _FakeEntityRegistry:
    def __init__(self, entries: list[Any]) -> None:
        self.entities = {entry.entity_id: entry for entry in entries}


def test_discovery_from_ha_registries_and_exclusions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        area_reg = _FakeAreaRegistry([("salon", "Salon"), ("cuisine", "Cuisine")])
        device_reg = _FakeDeviceRegistry({"dev_esp": "salon", "dev_plug": "cuisine"})
        entity_entries = [
            types.SimpleNamespace(
                entity_id="sensor.esp32_salon_csi_variance",
                platform="esphome",
                area_id=None,
                device_id="dev_esp",
                device_class=None,
                original_device_class=None,
                unique_id="esp_csi_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.ftm_distance_node",
                platform="mqtt",
                area_id="cuisine",
                device_id=None,
                device_class=None,
                original_device_class=None,
                unique_id="ftm_node_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.porte_entree",
                platform="zha",
                area_id="salon",
                device_id=None,
                device_class="door",
                original_device_class=None,
                unique_id="door_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.fenetre_cuisine",
                platform="zha",
                area_id="cuisine",
                device_id=None,
                device_class="window",
                original_device_class=None,
                unique_id="win_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_frigo_power",
                platform="zha",
                area_id=None,
                device_id="dev_plug",
                device_class=None,
                original_device_class="power",
                unique_id="plug_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.disabled_csi",
                platform="esphome",
                area_id="salon",
                device_id=None,
                device_class=None,
                original_device_class=None,
                unique_id="csi_disabled",
                disabled_by="user",
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.echomap_salon_occupancy",
                platform=DOMAIN,
                area_id="salon",
                device_id=None,
                device_class="occupancy",
                original_device_class=None,
                unique_id="own_occ",
                disabled_by=None,
            ),
        ]
        entity_reg = _FakeEntityRegistry(entity_entries)

        monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
        monkeypatch.setattr(discovery, "dr", types.SimpleNamespace(async_get=lambda _h: device_reg))
        monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))

        hass = types.SimpleNamespace(states=_FakeStatesManager())
        result = await async_discover_ha_context(
            hass, excluded_entities=["binary_sensor.fenetre_cuisine"]
        )

        assert result["rooms"] == [
            {"area_id": "cuisine", "name": "Cuisine"},
            {"area_id": "salon", "name": "Salon"},
        ]
        assert [s["entity_id"] for s in result["csi_sensors"]] == [
            "sensor.esp32_salon_csi_variance",
            "sensor.ftm_distance_node",
        ]
        assert result["csi_sensors"][0]["area_id"] == "salon"
        assert [s["entity_id"] for s in result["door_sensors"]] == [
            "binary_sensor.porte_entree"
        ]
        assert [s["entity_id"] for s in result["power_sensors"]] == [
            "sensor.prise_frigo_power"
        ]
        assert result["entity_areas"] == {
            "binary_sensor.porte_entree": "salon",
            "sensor.esp32_salon_csi_variance": "salon",
            "sensor.ftm_distance_node": "cuisine",
            "sensor.prise_frigo_power": "cuisine",
        }

        merged_disabled = merge_discovery_with_options(
            result,
            auto_discover=False,
            excluded_entities=["sensor.manual_excluded"],
            manual_rooms=["bureau"],
            manual_deterministic=["binary_sensor.manual_door", "sensor.manual_excluded"],
            manual_csi=["sensor.manual_csi"],
        )
        assert merged_disabled["rooms"] == [{"area_id": "bureau", "name": "bureau"}]
        assert merged_disabled["deterministic_entities"] == ["binary_sensor.manual_door"]
        assert merged_disabled["csi_sensors"] == ["sensor.manual_csi"]

    asyncio.run(_run())


def test_discovery_states_fallback_and_options_flow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        monkeypatch.setattr(discovery, "ar", None)
        monkeypatch.setattr(discovery, "dr", None)
        monkeypatch.setattr(discovery, "er", None)

        states = _FakeStatesManager(
            [
                _FakeState(
                    "sensor.esp_respiration",
                    "0.42",
                    {"area_id": "chambre", "platform": "esphome"},
                ),
                _FakeState(
                    "binary_sensor.baie_vitree",
                    "off",
                    {"area_id": "salon", "device_class": "opening"},
                ),
                _FakeState(
                    "sensor.tv_power",
                    "85.5",
                    {"area_id": "salon", "device_class": "power"},
                ),
            ]
        )
        hass = types.SimpleNamespace(states=states)
        discovered = await async_discover_ha_context(hass)

        assert [r["area_id"] for r in discovered["rooms"]] == ["chambre", "salon"]
        assert [s["entity_id"] for s in discovered["csi_sensors"]] == [
            "sensor.esp_respiration"
        ]
        assert [s["entity_id"] for s in discovered["door_sensors"]] == [
            "binary_sensor.baie_vitree"
        ]
        assert [s["entity_id"] for s in discovered["power_sensors"]] == [
            "sensor.tv_power"
        ]

        entry = types.SimpleNamespace(
            data={CONF_ENGINE_URL: "http://127.0.0.1:8765", CONF_POLL_INTERVAL: 0.25},
            options={},
        )
        flow = EchoMapOptionsFlow(entry)
        saved = await flow.async_step_init(
            {
                CONF_POLL_INTERVAL: 0.25,
                CONF_AUTO_DISCOVER: False,
                CONF_EXCLUDED_ENTITIES: ["sensor.tv_power"],
                CONF_ROOM_ENTITIES: [],
                CONF_DETERMINISTIC_ENTITIES: [],
                CONF_CSI_SENSORS: [],
            }
        )
        assert saved["data"][CONF_AUTO_DISCOVER] is False
        assert saved["data"][CONF_EXCLUDED_ENTITIES] == ["sensor.tv_power"]

    asyncio.run(_run())


def test_hub_setup_and_registry_update_reaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        pushed: list[dict[str, Any]] = []
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_ingest=lambda payload: pushed.append(dict(payload)) or {"status": "ingested"},
        )
        await server.start()
        try:
            area_reg = _FakeAreaRegistry([("salon", "Salon")])
            entity_entries = [
                types.SimpleNamespace(
                    entity_id="binary_sensor.porte_salon",
                    platform="zha",
                    area_id="salon",
                    device_id=None,
                    device_class="door",
                    original_device_class=None,
                    unique_id="door_salon",
                    disabled_by=None,
                )
            ]
            entity_reg = _FakeEntityRegistry(entity_entries)

            monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
            monkeypatch.setattr(discovery, "dr", None)
            monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))

            states = _FakeStatesManager(
                [
                    _FakeState("binary_sensor.porte_salon", "on", {"area_id": "salon"}),
                    _FakeState("sensor.csi_cuisine_variance", "0.55", {"area_id": "cuisine"}),
                ]
            )
            bus = _FakeBus()

            class _EntriesMgr:
                async def async_forward_entry_setups(self, _e: Any, _p: Any) -> None:
                    return None

                async def async_unload_platforms(self, _e: Any, _p: Any) -> bool:
                    return True

            hass = types.SimpleNamespace(
                data={},
                states=states,
                bus=bus,
                http=types.SimpleNamespace(
                    async_register_static_paths=lambda _c: asyncio.sleep(0)
                ),
                config_entries=_EntriesMgr(),
                config=types.SimpleNamespace(path=lambda *parts: str(tmp_path / parts[-1])),
            )
            entry = types.SimpleNamespace(
                entry_id="auto_entry_1",
                data={CONF_ENGINE_URL: f"http://127.0.0.1:{server.bound_port}"},
                options={CONF_AUTO_DISCOVER: True, CONF_EXCLUDED_ENTITIES: []},
            )

            assert await async_setup_entry(hass, entry) is True
            await asyncio.sleep(0.1)

            assert len(pushed) >= 1
            assert pushed[0]["rooms"] == [{"area_id": "salon", "name": "Salon"}]
            assert pushed[0]["door_events"][0]["door_id"] == "binary_sensor.porte_salon"
            assert any(
                "binary_sensor.porte_salon" in eids
                for eids, _cb in hass.data.get("_tracked_state_listeners", [])
            )

            # Simulate adding a new area and a new CSI sensor in HA registries.
            area_reg._areas["cuisine"] = types.SimpleNamespace(id="cuisine", name="Cuisine")
            entity_reg.entities["sensor.csi_cuisine_variance"] = types.SimpleNamespace(
                entity_id="sensor.csi_cuisine_variance",
                platform="esphome",
                area_id="cuisine",
                device_id=None,
                device_class=None,
                original_device_class=None,
                unique_id="csi_cuisine",
                disabled_by=None,
            )

            # Rebind debounce to a tiny interval and fire registry events.
            hub: EchoMapHub = hass.data[DOMAIN][DATA_HUB]
            # Wait for default 1.0s debounce window after firing event.
            bus.async_fire("area_registry_updated", {"action": "create"})
            bus.async_fire("entity_registry_updated", {"action": "create"})
            await asyncio.sleep(1.2)

            assert any(
                "sensor.csi_cuisine_variance" in eids
                for eids, _cb in hass.data.get("_tracked_state_listeners", [])
            )
            assert any(
                len(item.get("rooms", [])) == 2
                and "sensor.csi_cuisine_variance" in item.get("csi_samples", {})
                for item in pushed
            )
            assert len(hub.discovered_context["rooms"]) == 2
            assert await async_unload_entry(hass, entry) is True
        finally:
            await server.stop()

    asyncio.run(_run())


def test_dynamic_hot_entity_creation_and_shared_device_info(tmp_path: Path) -> None:
    async def _run() -> None:
        hass = types.SimpleNamespace(
            data={},
            config=types.SimpleNamespace(path=lambda *parts: ""),
        )
        hub = EchoMapHub(
            hass,
            engine_url="http://127.0.0.1:8765",
            layout_storage_path=tmp_path / "layout.json",
        )
        entry = types.SimpleNamespace(entry_id="entry_hot_1", options={})
        hass.data[DOMAIN] = {
            DATA_HUB: hub,
            DATA_ENTRIES: {entry.entry_id: {"hub": hub, "unsubs": []}},
        }

        added_trackers: list[EchoMapTargetTracker] = []
        added_sensors: list[Any] = []
        added_diag_sensors: list[Any] = []

        await async_setup_device_trackers(hass, entry, added_trackers.extend)
        await async_setup_binary_sensors(hass, entry, added_sensors.extend)
        await async_setup_sensors(hass, entry, added_diag_sensors.extend)

        # Empty snapshot on startup adds no occupancy/tracker entities; diagnostic connectivity sensor is created immediately.
        assert added_trackers == []
        assert [s.unique_id for s in added_sensors] == [
            "entry_hot_1_echomap_engine_connected"
        ]
        assert len(added_diag_sensors) == 4
        hub.ingest_snapshot({"timestamp": 1.0, "rooms": [], "targets": []})
        assert added_trackers == []
        assert [s.unique_id for s in added_sensors] == [
            "entry_hot_1_echomap_engine_connected"
        ]

        # First real snapshot arrives later: hot-adds person_1 and salon.
        hub.ingest_snapshot(
            {
                "timestamp": 2.0,
                "rooms": [{"area_id": "salon", "name": "Salon"}],
                "targets": [
                    {"id": "person_1", "x": 1.5, "y": 2.0, "area_id": "salon"}
                ],
            }
        )
        assert [t.unique_id for t in added_trackers] == ["entry_hot_1_tracker_person_1"]
        occ_uids = [
            s.unique_id
            for s in added_sensors
            if isinstance(s, EchoMapRoomOccupancySensor)
        ]
        assert occ_uids == ["entry_hot_1_occupancy_salon"]

        # Second snapshot adds person_2 + cuisine_ilot without duplicating person_1/salon.
        hub.ingest_snapshot(
            {
                "timestamp": 3.0,
                "rooms": [
                    {
                        "area_id": "salon",
                        "name": "Salon",
                        "subzones": [{"subzone_id": "salon_canape", "name": "Canapé"}],
                    }
                ],
                "targets": [
                    {"id": "person_1", "x": 1.6, "y": 2.1, "area_id": "salon"},
                    {"id": "person_2", "x": 5.0, "y": 1.2, "area_id": "cuisine"},
                ],
            }
        )
        tracker_uids = [t.unique_id for t in added_trackers]
        sensor_uids = [
            s.unique_id
            for s in added_sensors
            if isinstance(s, EchoMapRoomOccupancySensor)
        ]
        assert tracker_uids == [
            "entry_hot_1_tracker_person_1",
            "entry_hot_1_tracker_person_2",
        ]
        assert len(tracker_uids) == len(set(tracker_uids))
        assert set(sensor_uids) == {
            "entry_hot_1_occupancy_salon",
            "entry_hot_1_occupancy_salon_canape",
            "entry_hot_1_occupancy_cuisine",
        }
        assert len(sensor_uids) == len(set(sensor_uids))

        # Shared DeviceInfo across all 4 platforms.
        expected_device_info = {
            "identifiers": {(DOMAIN, "entry_hot_1")},
            "name": "EchoMap",
            "manufacturer": "EchoMap",
        }
        btn = EchoMapCalibrateButton("entry_hot_1", hub)
        assert dict(added_trackers[0].device_info) == expected_device_info
        assert dict(added_sensors[0].device_info) == expected_device_info
        assert dict(added_sensors[1].device_info) == expected_device_info
        assert dict(btn.device_info) == expected_device_info
        for diag_sensor in added_diag_sensors:
            assert dict(diag_sensor.device_info) == expected_device_info

        await hub.async_stop()

    asyncio.run(_run())



def test_zigbee_plug_grouping_by_device_name_and_z2m_deduplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        area_reg = _FakeAreaRegistry([("salon", "Salon"), ("buanderie", "Buanderie")])
        device_reg = types.SimpleNamespace(
            devices={
                "dev_buanderie": types.SimpleNamespace(
                    id="dev_buanderie",
                    name="Prise_Buanderie",
                    name_by_user=None,
                    area_id=None,
                    floor_id=None,
                ),
                "dev_elena": types.SimpleNamespace(
                    id="dev_elena",
                    name="Smart Plug Elena",
                    name_by_user="prise_elena",
                    area_id=None,
                    floor_id=None,
                ),
                "dev_entree": types.SimpleNamespace(
                    id="dev_entree",
                    name="Prise_Entree",
                    name_by_user=None,
                    area_id=None,
                    floor_id=None,
                ),
                "dev_garage": types.SimpleNamespace(
                    id="dev_garage",
                    name="Prise_porte_garage",
                    name_by_user=None,
                    area_id=None,
                    floor_id=None,
                ),
                "dev_tele": types.SimpleNamespace(
                    id="dev_tele",
                    name="Prise_télé",
                    name_by_user=None,
                    area_id="salon",
                    floor_id="rdc",
                ),
            },
            async_get=lambda did: device_reg.devices.get(did),
        )
        entity_entries = [
            # Multi-entity plug grouped under Prise_Buanderie
            types.SimpleNamespace(
                entity_id="sensor.prise_buanderie_power",
                platform="mqtt",
                area_id=None,
                device_id="dev_buanderie",
                device_class="power",
                original_device_class=None,
                unique_id="z2m_buanderie_power",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_buanderie_current",
                platform="mqtt",
                area_id=None,
                device_id="dev_buanderie",
                device_class="current",
                original_device_class=None,
                unique_id="z2m_buanderie_current",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_buanderie_energy",
                platform="mqtt",
                area_id=None,
                device_id="dev_buanderie",
                device_class="energy",
                original_device_class=None,
                unique_id="z2m_buanderie_energy",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="switch.prise_buanderie",
                platform="mqtt",
                area_id=None,
                device_id="dev_buanderie",
                device_class="outlet",
                original_device_class=None,
                unique_id="z2m_buanderie_switch",
                disabled_by=None,
            ),
            # Plug with name_by_user override
            types.SimpleNamespace(
                entity_id="sensor.plug_x_power",
                platform="mqtt",
                area_id=None,
                device_id="dev_elena",
                device_class="power",
                original_device_class=None,
                unique_id="z2m_elena_power",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="switch.plug_x",
                platform="mqtt",
                area_id=None,
                device_id="dev_elena",
                device_class="outlet",
                original_device_class=None,
                unique_id="z2m_elena_switch",
                disabled_by=None,
            ),
            # Other named Zigbee plugs without floor
            types.SimpleNamespace(
                entity_id="switch.prise_entree",
                platform="zigbee2mqtt",
                area_id=None,
                device_id="dev_entree",
                device_class="outlet",
                original_device_class=None,
                unique_id="z2m_entree_switch",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_porte_garage_power",
                platform="mqtt",
                area_id=None,
                device_id="dev_garage",
                device_class="power",
                original_device_class=None,
                unique_id="z2m_garage_power",
                disabled_by=None,
            ),
            # Assigned plug with accented device name
            types.SimpleNamespace(
                entity_id="sensor.prise_tele_power",
                platform="mqtt",
                area_id=None,
                device_id="dev_tele",
                device_class="power",
                original_device_class=None,
                unique_id="z2m_tele_power",
                disabled_by=None,
            ),
            # Fallback cleaned entity name when device has no device_id
            types.SimpleNamespace(
                entity_id="sensor.prise_bureau_power",
                platform="zha",
                area_id=None,
                device_id=None,
                device_class="power",
                original_device_class=None,
                unique_id="zha_bureau_power",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="switch.prise_bureau",
                platform="zha",
                area_id=None,
                device_id=None,
                device_class="outlet",
                original_device_class=None,
                unique_id="zha_bureau_switch",
                disabled_by=None,
            ),
        ]
        entity_reg = _FakeEntityRegistry(entity_entries)

        monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
        monkeypatch.setattr(discovery, "dr", types.SimpleNamespace(async_get=lambda _h: device_reg))
        monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))
        monkeypatch.setattr(discovery, "fr", None)

        hass = types.SimpleNamespace(states=_FakeStatesManager())
        result = await async_discover_ha_context(hass)

        nodes_by_id = {n["id"]: n for n in result["nodes"]}
        assert set(nodes_by_id.keys()) == {
            "Prise_Buanderie",
            "prise_elena",
            "Prise_Entree",
            "Prise_porte_garage",
            "Prise_télé",
            "prise_bureau",
        }
        assert "sensor.prise_buanderie_power" not in nodes_by_id
        assert nodes_by_id["Prise_Buanderie"]["entity_id"] == "sensor.prise_buanderie_power"
        assert nodes_by_id["Prise_Buanderie"]["entity_ids"] == [
            "sensor.prise_buanderie_current",
            "sensor.prise_buanderie_energy",
            "sensor.prise_buanderie_power",
            "switch.prise_buanderie",
        ]
        assert nodes_by_id["prise_bureau"]["entity_ids"] == [
            "sensor.prise_bureau_power",
            "switch.prise_bureau",
        ]

        # Case-insensitive deduplication with Zigbee2MQTT topology nodes
        z2m_nodes = {
            "0x00158d0001": ZigbeeNode(
                ieee="0x00158d0001",
                friendly_name="prise_buanderie",  # differs in case from Prise_Buanderie
                device_type="Router",
                source="zigbee2mqtt",
            ),
            "0x00158d0002": ZigbeeNode(
                ieee="0x00158d0002",
                friendly_name="PRISE_ELENA",  # differs in case from prise_elena
                device_type="Router",
                source="zigbee2mqtt",
            ),
            "0x00158d0003": ZigbeeNode(
                ieee="0x00158d0003",
                friendly_name="Prise_Veranda",  # new Z2M-only plug without HA floor
                device_type="Router",
                source="zigbee2mqtt",
            ),
        }
        deduped = deduplicate_nodes_with_zigbee(result["nodes"], z2m_nodes)
        deduped_ids = [n["id"] for n in deduped]
        assert len(deduped_ids) == 7
        assert set(deduped_ids) == {
            "Prise_Buanderie",
            "prise_elena",
            "Prise_Entree",
            "Prise_porte_garage",
            "Prise_télé",
            "prise_bureau",
            "Prise_Veranda",
        }
        deduped_by_id = {n["id"]: n for n in deduped}
        assert deduped_by_id["Prise_Buanderie"]["ieee"] == "0x00158d0001"
        assert deduped_by_id["Prise_Veranda"]["floor_id"] is None

        # Verify hub topology push integrates Z2M nodes without duplicating HA plugs
        hub = EchoMapHub(hass, engine_url="http://127.0.0.1:8765")
        await hub.async_refresh_discovery(auto_discover=True, push_to_engine=False)

        class _FakeZ2MCollector:
            async def async_collect(self, *, force: bool = False) -> TopologySnapshot:
                return TopologySnapshot(
                    nodes=z2m_nodes,
                    links=[ZigbeeLink("0x00158d0001", "0x00158d0002", 180)],
                    source="zigbee2mqtt",
                )

        await hub.async_push_topology(_FakeZ2MCollector())
        hub_node_ids = [n["id"] for n in hub.discovered_context["nodes"]]
        assert len(hub_node_ids) == 7
        assert "Prise_Veranda" in hub_node_ids
        unassigned = sorted(
            n["id"] for n in hub.discovered_context["nodes"] if not n.get("floor_id")
        )
        assert unassigned == [
            "Prise_Buanderie",
            "Prise_Entree",
            "Prise_Veranda",
            "Prise_porte_garage",
            "prise_bureau",
            "prise_elena",
        ]
        await hub.async_stop()

    asyncio.run(_run())



def test_diagnostic_entities_and_engine_connectivity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        assert "sensor" in PLATFORMS

        area_reg = _FakeAreaRegistry([("salon", "Salon")])
        device_reg = types.SimpleNamespace(
            devices={
                "dev_p1": types.SimpleNamespace(
                    id="dev_p1",
                    name="Prise_Buanderie",
                    name_by_user=None,
                    area_id=None,
                    floor_id=None,
                ),
                "dev_p2": types.SimpleNamespace(
                    id="dev_p2",
                    name="Prise_Salon",
                    name_by_user=None,
                    area_id="salon",
                    floor_id="rdc",
                ),
            },
            async_get=lambda did: device_reg.devices.get(did),
        )
        entity_reg = _FakeEntityRegistry(
            [
                types.SimpleNamespace(
                    entity_id="sensor.prise_buanderie_power",
                    platform="mqtt",
                    area_id=None,
                    device_id="dev_p1",
                    device_class="power",
                    original_device_class=None,
                    unique_id="p1",
                    disabled_by=None,
                ),
                types.SimpleNamespace(
                    entity_id="sensor.prise_salon_power",
                    platform="mqtt",
                    area_id=None,
                    device_id="dev_p2",
                    device_class="power",
                    original_device_class=None,
                    unique_id="p2",
                    disabled_by=None,
                ),
                types.SimpleNamespace(
                    entity_id="binary_sensor.porte_entree",
                    platform="zha",
                    area_id="salon",
                    device_id=None,
                    device_class="door",
                    original_device_class=None,
                    unique_id="d1",
                    disabled_by=None,
                ),
                types.SimpleNamespace(
                    entity_id="binary_sensor.fenetre_salon",
                    platform="zha",
                    area_id="salon",
                    device_id=None,
                    device_class="window",
                    original_device_class=None,
                    unique_id="d2",
                    disabled_by=None,
                ),
            ]
        )

        monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
        monkeypatch.setattr(discovery, "dr", types.SimpleNamespace(async_get=lambda _h: device_reg))
        monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))
        monkeypatch.setattr(discovery, "fr", None)

        hass = types.SimpleNamespace(
            data={},
            states=_FakeStatesManager(),
            config=types.SimpleNamespace(path=lambda *parts: ""),
        )
        hub = EchoMapHub(
            hass,
            engine_url="http://127.0.0.1:8765",
            layout_storage_path=tmp_path / "layout.json",
        )
        await hub.async_refresh_discovery(auto_discover=True, push_to_engine=False)

        entry = types.SimpleNamespace(entry_id="diag_entry_1", options={})
        hass.data[DOMAIN] = {
            DATA_HUB: hub,
            DATA_ENTRIES: {entry.entry_id: {"hub": hub, "unsubs": []}},
        }

        diag_sensors: list[Any] = []
        diag_binary: list[Any] = []
        await async_setup_sensors(hass, entry, diag_sensors.extend)
        await async_setup_binary_sensors(hass, entry, diag_binary.extend)

        by_uid = {s.unique_id: s for s in diag_sensors}
        nodes_sensor: EchoMapNodesCountSensor = by_uid["diag_entry_1_echomap_nodes_count"]
        doors_sensor: EchoMapDoorsCountSensor = by_uid["diag_entry_1_echomap_doors_count"]
        unassigned_sensor: EchoMapUnassignedNodesCountSensor = by_uid[
            "diag_entry_1_echomap_unassigned_nodes_count"
        ]
        mode_sensor: EchoMapEngineModeSensor = by_uid["diag_entry_1_echomap_engine_mode"]
        connected_sensor = next(
            b for b in diag_binary if isinstance(b, EchoMapEngineConnectedBinarySensor)
        )

        assert nodes_sensor.entity_category == "diagnostic"
        assert doors_sensor.entity_category == "diagnostic"
        assert unassigned_sensor.entity_category == "diagnostic"
        assert mode_sensor.entity_category == "diagnostic"
        assert connected_sensor.entity_category == "diagnostic"
        assert connected_sensor.device_class == "connectivity"

        assert nodes_sensor.native_value == 2
        assert nodes_sensor.extra_state_attributes["nodes"] == [
            "Prise_Buanderie",
            "Prise_Salon",
        ]
        assert doors_sensor.native_value == 2
        assert doors_sensor.extra_state_attributes["doors"] == [
            "binary_sensor.fenetre_salon",
            "binary_sensor.porte_entree",
        ]
        assert unassigned_sensor.native_value == 1
        assert unassigned_sensor.extra_state_attributes["unassigned_nodes"] == [
            "Prise_Buanderie"
        ]

        # Initially offline
        assert connected_sensor.is_on is False
        assert mode_sensor.native_value == "offline"

        # Demo snapshot sets connected=True and mode=demo
        hub.ingest_snapshot(
            {
                "timestamp": 1.0,
                "mode": "demo",
                "rooms": [],
                "targets": [],
                "unassigned_nodes": ["Prise_Buanderie", "prise_elena"],
            }
        )
        assert connected_sensor.is_on is True
        assert mode_sensor.native_value == "demo"
        assert unassigned_sensor.native_value == 2
        assert unassigned_sensor.extra_state_attributes["unassigned_nodes"] == [
            "Prise_Buanderie",
            "prise_elena",
        ]

        # Live snapshot sets mode=live
        hub.ingest_snapshot(
            {
                "timestamp": 2.0,
                "mode": "live",
                "rooms": [],
                "targets": [],
            }
        )
        assert connected_sensor.is_on is True
        assert mode_sensor.native_value == "live"

        # Failed fetch marks engine disconnected and offline
        async def _failing_get(_url: str) -> dict[str, Any]:
            raise ConnectionRefusedError("engine down")

        hub._http_get = _failing_get
        with pytest.raises(ConnectionRefusedError):
            await hub.async_fetch_snapshot()

        assert connected_sensor.is_on is False
        assert mode_sensor.native_value == "offline"

        expected_device_info = {
            "identifiers": {(DOMAIN, "diag_entry_1")},
            "name": "EchoMap",
            "manufacturer": "EchoMap",
        }
        for ent in [*diag_sensors, connected_sensor]:
            assert dict(ent.device_info) == expected_device_info

        await hub.async_stop()

    asyncio.run(_run())



def test_nspanel_and_diagnostic_entities_filtered_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        area_reg = _FakeAreaRegistry([("salon", "Salon"), ("entree", "Entrée")])
        device_reg = types.SimpleNamespace(
            devices={
                "dev_nspanel": types.SimpleNamespace(
                    id="dev_nspanel",
                    name="NSPanel Entree",
                    name_by_user=None,
                    area_id="entree",
                    floor_id=None,
                ),
                "dev_tele": types.SimpleNamespace(
                    id="dev_tele",
                    name="Prise_télé",
                    name_by_user=None,
                    area_id="salon",
                    floor_id=None,
                ),
                "dev_radiateur": types.SimpleNamespace(
                    id="dev_radiateur",
                    name="Radiateur Salon",
                    name_by_user=None,
                    area_id="salon",
                    floor_id=None,
                ),
            },
            async_get=lambda did: device_reg.devices.get(did),
        )
        entity_entries = [
            # Real NSPanel ESPHome entities that MUST be ignored
            types.SimpleNamespace(
                entity_id="sensor.nspanel_blueprint",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class=None,
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Blueprint",
                unique_id="ns_bp",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_current_page",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class=None,
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Current Page",
                unique_id="ns_page",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_display_mode",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class="enum",
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Display Mode",
                unique_id="ns_mode",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_display_current_brightness",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class=None,
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Display Brightness",
                unique_id="ns_bright",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_rssi",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class="signal_strength",
                original_device_class=None,
                entity_category="diagnostic",
                original_name="NSPanel RSSI",
                unique_id="ns_rssi",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_temperature",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class="temperature",
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Temperature",
                unique_id="ns_temp",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.nspanel_version_esphome",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class=None,
                original_device_class=None,
                entity_category="diagnostic",
                original_name="NSPanel Version ESPHome",
                unique_id="ns_ver",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.nspanel_nextion_display",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class="connectivity",
                original_device_class=None,
                entity_category="diagnostic",
                original_name="NSPanel Nextion Display",
                unique_id="ns_nextion",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.nspanel_left_button",
                platform="esphome",
                area_id="entree",
                device_id="dev_nspanel",
                device_class=None,
                original_device_class=None,
                entity_category=None,
                original_name="NSPanel Left Button",
                unique_id="ns_btn",
                disabled_by=None,
            ),
            # Other non-EchoMap sensors (diagnostic CSI-like name, battery, radiator energy)
            types.SimpleNamespace(
                entity_id="sensor.esp_diagnostic_csi_debug",
                platform="esphome",
                area_id="salon",
                device_id=None,
                device_class=None,
                original_device_class=None,
                entity_category="diagnostic",
                original_name="CSI Debug",
                unique_id="csi_diag",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.porte_entree_battery",
                platform="zha",
                area_id="entree",
                device_id=None,
                device_class="battery",
                original_device_class=None,
                entity_category="diagnostic",
                original_name="Batterie",
                unique_id="bat_1",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.radiateur_salon_energy",
                platform="zha",
                area_id="salon",
                device_id="dev_radiateur",
                device_class="energy",
                original_device_class=None,
                entity_category=None,
                original_name="Radiateur Energy",
                unique_id="rad_energy",
                disabled_by=None,
            ),
            # Valid EchoMap entities that MUST be discovered
            types.SimpleNamespace(
                entity_id="sensor.esp32_salon_csi_variance",
                platform="esphome",
                area_id="salon",
                device_id=None,
                device_class=None,
                original_device_class=None,
                entity_category=None,
                original_name="Salon CSI Variance",
                unique_id="esp_salon_csi",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="sensor.prise_tele_power",
                platform="mqtt",
                area_id=None,
                device_id="dev_tele",
                device_class="power",
                original_device_class=None,
                entity_category=None,
                original_name="Prise télé Power",
                unique_id="tele_power",
                disabled_by=None,
            ),
            types.SimpleNamespace(
                entity_id="binary_sensor.capteur_porte_entree_contact",
                platform="zha",
                area_id="entree",
                device_id=None,
                device_class="door",
                original_device_class=None,
                entity_category=None,
                original_name="Porte Entrée",
                unique_id="door_entree",
                disabled_by=None,
            ),
        ]
        entity_reg = _FakeEntityRegistry(entity_entries)

        monkeypatch.setattr(discovery, "ar", types.SimpleNamespace(async_get=lambda _h: area_reg))
        monkeypatch.setattr(discovery, "dr", types.SimpleNamespace(async_get=lambda _h: device_reg))
        monkeypatch.setattr(discovery, "er", types.SimpleNamespace(async_get=lambda _h: entity_reg))
        monkeypatch.setattr(discovery, "fr", None)

        states = _FakeStatesManager(
            [
                _FakeState("sensor.nspanel_blueprint", "4.3.7"),
                _FakeState("sensor.nspanel_display_mode", "screensaver"),
                _FakeState("sensor.nspanel_current_page", "home"),
                _FakeState("sensor.nspanel_rssi", "-55"),
                _FakeState("sensor.esp32_salon_csi_variance", "0.28"),
                _FakeState("sensor.prise_tele_power", "42.5"),
                _FakeState("binary_sensor.capteur_porte_entree_contact", "off"),
            ]
        )
        hass = types.SimpleNamespace(
            data={},
            states=states,
            config=types.SimpleNamespace(path=lambda *parts: ""),
        )

        discovered = await async_discover_ha_context(hass)
        assert [s["entity_id"] for s in discovered["csi_sensors"]] == [
            "sensor.esp32_salon_csi_variance"
        ]
        assert [s["entity_id"] for s in discovered["power_sensors"]] == [
            "sensor.prise_tele_power"
        ]
        assert [s["entity_id"] for s in discovered["door_sensors"]] == [
            "binary_sensor.capteur_porte_entree_contact"
        ]
        node_ids = [n["id"] for n in discovered["nodes"]]
        assert node_ids == ["Prise_télé", "sensor.esp32_salon_csi_variance"]
        assert not any("nspanel" in nid.lower() for nid in node_ids)
        assert not any("radiateur" in nid.lower() for nid in node_ids)
        assert not any("battery" in nid.lower() for nid in node_ids)

        # Verify hub ignores non-numeric values ("screensaver", "4.3.7", "", "unknown", "unavailable")
        posted: list[dict[str, Any]] = []

        async def _fake_post(_url: str, payload: dict[str, Any]) -> dict[str, Any]:
            posted.append(dict(payload))
            return {"status": "ingested"}

        hub = EchoMapHub(
            hass,
            engine_url="http://127.0.0.1:8765",
            layout_storage_path=tmp_path / "layout.json",
            http_post=_fake_post,
        )
        await hub.async_refresh_discovery(auto_discover=True, push_to_engine=False)

        for bad_val in ("", "unknown", "unavailable", "screensaver", "4.3.7"):
            states.add(_FakeState("sensor.esp32_salon_csi_variance", bad_val))
            states.add(_FakeState("sensor.prise_tele_power", bad_val))
            ctx_payload = hub.build_context_ingest_payload()
            assert "csi_samples" not in ctx_payload
            assert "plug_states" not in ctx_payload

            res = await hub.async_push_ingest(
                {
                    "csi_samples": {"sensor.esp32_salon_csi_variance": bad_val},
                    "plug_states": [
                        {"entity_id": "sensor.prise_tele_power", "area_id": "salon", "power_w": bad_val}
                    ],
                }
            )
            assert res is None
            assert posted == []

        await hub.async_stop()

    asyncio.run(_run())



def test_device_registry_area_inheritance_and_nspanel_temperature_rejected(monkeypatch) -> None:
    from types import SimpleNamespace
    import custom_components.echomap.discovery as disc

    area_reg = _FakeAreaRegistry([("salon", "Salon")])
    area_reg._areas["salon"].floor_id = "rdc"
    dev_reg = SimpleNamespace(
        async_get=lambda did: SimpleNamespace(id="dev_esp", name="ESP32 Salon", area_id="salon", floor_id=None)
        if did == "dev_esp"
        else None
    )
    ent_reg = _FakeEntityRegistry(
        [
            SimpleNamespace(
                entity_id="sensor.esp32_salon_csi_variance",
                platform="esphome",
                device_id="dev_esp",
                area_id=None,
                unique_id="esp_csi",
            ),
            SimpleNamespace(
                entity_id="sensor.nspanel_temperature",
                platform="esphome",
                device_id=None,
                area_id=None,
                device_class="temperature",
                unit_of_measurement="°C",
            ),
        ]
    )
    states = _FakeStatesManager(
        [
            _FakeState("sensor.esp32_salon_csi_variance", "0.25"),
            _FakeState("sensor.nspanel_temperature", "22.5", {"unit_of_measurement": "°C"}),
        ]
    )
    monkeypatch.setattr(disc, "er", SimpleNamespace(async_get=lambda _h: ent_reg))
    monkeypatch.setattr(disc, "ar", SimpleNamespace(async_get=lambda _h: area_reg))
    monkeypatch.setattr(disc, "dr", SimpleNamespace(async_get=lambda _h: dev_reg))

    ctx = asyncio.run(disc.async_discover_ha_context(SimpleNamespace(states=states)))
    assert [c["entity_id"] for c in ctx["csi_sensors"]] == ["sensor.esp32_salon_csi_variance"]
    csi_nodes = [n for n in ctx["nodes"] if n["entity_id"] == "sensor.esp32_salon_csi_variance"]
    assert len(csi_nodes) == 1
    assert csi_nodes[0]["area_id"] == "salon"
    assert csi_nodes[0]["floor_id"] == "rdc"


def test_zigbee2mqtt_bridge_and_stale_nspanel_layout_overrides_scrubbed(monkeypatch) -> None:
    from types import SimpleNamespace
    import custom_components.echomap.discovery as disc
    from echomap_engine.engine import LiveIngestionPipeline

    area_reg = _FakeAreaRegistry([("salon", "Salon")])
    area_reg._areas["salon"].floor_id = "rdc"
    dev_reg = SimpleNamespace(
        async_get=lambda did: {
            "dev_bridge": SimpleNamespace(id="dev_bridge", name="Zigbee2MQTT Bridge", area_id=None, floor_id=None),
            "dev_plug": SimpleNamespace(id="dev_plug", name="Prise Salon", area_id="salon", floor_id=None),
        }.get(did)
    )
    ent_reg = _FakeEntityRegistry(
        [
            SimpleNamespace(
                entity_id="switch.zigbee2mqtt_bridge_permit_join",
                platform="mqtt",
                device_id="dev_bridge",
                area_id=None,
                device_class="",
            ),
            SimpleNamespace(
                entity_id="sensor.prise_salon_power",
                platform="mqtt",
                device_id="dev_plug",
                area_id=None,
                device_class="power",
                unit_of_measurement="W",
            ),
        ]
    )
    states = _FakeStatesManager(
        [
            _FakeState("switch.zigbee2mqtt_bridge_permit_join", "off"),
            _FakeState("sensor.prise_salon_power", "42.0", {"unit_of_measurement": "W", "device_class": "power"}),
        ]
    )
    monkeypatch.setattr(disc, "er", SimpleNamespace(async_get=lambda _h: ent_reg))
    monkeypatch.setattr(disc, "ar", SimpleNamespace(async_get=lambda _h: area_reg))
    monkeypatch.setattr(disc, "dr", SimpleNamespace(async_get=lambda _h: dev_reg))

    ctx = asyncio.run(disc.async_discover_ha_context(SimpleNamespace(states=states)))
    node_ids = [n["id"] for n in ctx["nodes"]]
    assert node_ids == ["Prise Salon"]

    pipeline = LiveIngestionPipeline()
    pipeline.set_layout_overrides(
        {
            "node_positions": {
                "sensor.nspanel_temperature": {"x": 1.0, "y": 1.0},
                "Zigbee2MQTT Bridge": {"x": 2.0, "y": 2.0},
                "Prise Salon": {"x": 3.0, "y": 2.0},
            },
            "node_floor_overrides": {
                "sensor.nspanel_blueprint": "rdc",
                "Zigbee2MQTT Bridge": "rdc",
            },
        }
    )
    snap = pipeline.ingest(
        {
            "rooms": [{"area_id": "salon", "name": "Salon", "floor_id": "rdc"}],
            "nodes": [
                {"id": "Prise Salon", "entity_id": "sensor.prise_salon_power", "area_id": "salon", "floor_id": "rdc", "kind": "plug"},
                {"id": "sensor.nspanel_rssi", "entity_id": "sensor.nspanel_rssi", "kind": "csi"},
                {"id": "Zigbee2MQTT Bridge", "entity_id": "switch.zigbee2mqtt_bridge_permit_join", "kind": "plug"},
            ],
        }
    )
    snap_node_ids = [n["id"] for n in snap["nodes"]]
    assert snap_node_ids == ["Prise Salon"]


def test_server_layout_overrides_scrub_persisted_nspanel_and_bridge(tmp_path) -> None:
    import json
    from echomap_engine.server import apply_layout_overrides, load_layout_overrides

    overrides_path = tmp_path / "layout_overrides.json"
    overrides_path.write_text(
        json.dumps(
            {
                "nodes": [
                    {"id": "sensor.nspanel_temperature", "x": 1.0, "y": 1.0},
                    {"id": "Zigbee2MQTT Bridge", "x": 2.0, "y": 1.0},
                    {"id": "Prise Salon", "x": 3.0, "y": 2.0},
                ],
                "node_positions": {
                    "sensor.nspanel_rssi": {"x": 1.0, "y": 1.0},
                    "Zigbee2MQTT Bridge": {"x": 2.0, "y": 1.0},
                    "Prise Salon": {"x": 3.5, "y": 2.5},
                },
                "node_floor_overrides": {
                    "sensor.nspanel_blueprint": "rdc",
                    "Zigbee2MQTT Bridge": "rdc",
                    "Prise Salon": "rdc",
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = load_layout_overrides(overrides_path)
    assert [n["id"] for n in loaded["nodes"]] == ["Prise Salon"]
    assert list(loaded["node_positions"].keys()) == ["Prise Salon"]
    assert list(loaded["node_floor_overrides"].keys()) == ["Prise Salon"]

    applied = apply_layout_overrides({"nodes": [{"id": "Prise Salon", "x": 0.0, "y": 0.0}]}, loaded)
    assert [n["id"] for n in applied["nodes"]] == ["Prise Salon"]
    assert applied["nodes"][0]["x"] == 3.5


def test_hub_apply_overrides_never_resurrects_nspanel_and_radiator_switches_filtered(monkeypatch) -> None:
    from types import SimpleNamespace
    import custom_components.echomap.discovery as disc
    from custom_components.echomap.hub import EchoMapHub

    area_reg = _FakeAreaRegistry([("salon", "Salon"), ("garage", "Garage")])
    area_reg._areas["salon"].floor_id = "rdc"
    area_reg._areas["garage"].floor_id = "cave"
    dev_reg = SimpleNamespace(
        async_get=lambda did: {
            "dev_rad": SimpleNamespace(id="dev_rad", name="Radiateur Salon", area_id="salon", floor_id=None),
            "dev_gar": SimpleNamespace(id="dev_gar", name="Porte_garage", area_id="garage", floor_id=None),
            "dev_plug": SimpleNamespace(id="dev_plug", name="Prise Salon", area_id="salon", floor_id=None),
        }.get(did)
    )
    ent_reg = _FakeEntityRegistry(
        [
            SimpleNamespace(entity_id="switch.radiateur_salon_scale_protection", platform="mqtt", device_id="dev_rad", area_id=None, device_class=""),
            SimpleNamespace(entity_id="switch.porte_garage_trigger", platform="mqtt", device_id="dev_gar", area_id=None, device_class=""),
            SimpleNamespace(entity_id="sensor.prise_salon_power", platform="mqtt", device_id="dev_plug", area_id=None, device_class="power", unit_of_measurement="W"),
        ]
    )
    states = _FakeStatesManager(
        [
            _FakeState("switch.radiateur_salon_scale_protection", "off"),
            _FakeState("switch.porte_garage_trigger", "off"),
            _FakeState("sensor.prise_salon_power", "25.0", {"unit_of_measurement": "W", "device_class": "power"}),
        ]
    )
    monkeypatch.setattr(disc, "er", SimpleNamespace(async_get=lambda _h: ent_reg))
    monkeypatch.setattr(disc, "ar", SimpleNamespace(async_get=lambda _h: area_reg))
    monkeypatch.setattr(disc, "dr", SimpleNamespace(async_get=lambda _h: dev_reg))

    ctx = asyncio.run(disc.async_discover_ha_context(SimpleNamespace(states=states)))
    assert [n["id"] for n in ctx["nodes"]] == ["Prise Salon"]

    hub = EchoMapHub(SimpleNamespace(states=states, bus=SimpleNamespace(async_fire=lambda *a, **k: None)))
    hub._layout_overrides = {
        "node_positions": {
            "sensor.nspanel_temperature": {"x": 1.0, "y": 1.0},
            "stale_removed_node": {"x": 2.0, "y": 2.0},
            "Prise Salon": {"x": 4.2, "y": 3.1},
        }
    }
    merged = hub.ingest_snapshot({"mode": "live", "nodes": [{"id": "Prise Salon", "x": 1.0, "y": 1.0}]})
    assert [n["id"] for n in merged["nodes"]] == ["Prise Salon"]
    assert merged["nodes"][0]["x"] == 4.2


def test_powered_off_esp32_unavailable_and_csi_ttl_clear_targets() -> None:
    from custom_components.echomap import _build_csi_ingest_payload
    from echomap_engine.engine import LiveIngestionPipeline

    # When ESP32 goes unavailable, HA emits unavailable_sensors instead of silently dropping it.
    unavail_payload = _build_csi_ingest_payload(
        "sensor.esp32_salon_csi_variance", _FakeState("sensor.esp32_salon_csi_variance", "unavailable")
    )
    assert unavail_payload == {"unavailable_sensors": ["sensor.esp32_salon_csi_variance"]}

    pipeline = LiveIngestionPipeline(csi_ttl_seconds=20.0)
    pipeline.ingest(
        {
            "timestamp": 1000.0,
            "rooms": [{"area_id": "salon", "name": "Salon", "floor_id": "rdc"}],
            "nodes": [
                {"id": "sensor.esp32_salon_csi_variance", "entity_id": "sensor.esp32_salon_csi_variance", "area_id": "salon", "floor_id": "rdc", "kind": "csi"},
                {"id": "Prise Salon", "entity_id": "sensor.prise_salon_power", "area_id": "salon", "floor_id": "rdc", "kind": "plug"},
            ],
            "csi_samples": {"sensor.esp32_salon_csi_variance": 0.9},
        }
    )
    snap_active = pipeline.step(timestamp=1001.0)
    assert len(snap_active["targets"]) >= 1

    # Powering off ESP32 sends unavailable_sensors -> CSI immediately purged, target expires after inactivity timeout.
    pipeline.ingest({"timestamp": 1002.0, "unavailable_sensors": ["sensor.esp32_salon_csi_variance"]})
    assert "sensor.esp32_salon_csi_variance" not in pipeline._csi_node_samples
    snap_after_timeout = pipeline.step(timestamp=1025.0)
    assert snap_after_timeout["targets"] == []

    # Even without unavailable_sensors, silent ESP32 expires via csi_ttl_seconds and target clears.
    pipeline.ingest({"timestamp": 2000.0, "csi_samples": {"sensor.esp32_salon_csi_variance": 0.9}})
    assert len(pipeline.step(timestamp=2001.0)["targets"]) >= 1
    pipeline.step(timestamp=2025.0)  # TTL (20s) expires CSI
    assert "sensor.esp32_salon_csi_variance" not in pipeline._csi_node_samples
    snap_ttl_cleared = pipeline.step(timestamp=2045.0)  # inactivity_timeout_s (15s) expires target
    assert snap_ttl_cleared["targets"] == []


def test_detection_thresholds_and_instant_target_disappearance() -> None:
    from echomap_engine.engine import LiveIngestionPipeline

    pipeline = LiveIngestionPipeline()
    pipeline.ingest(
        {
            "timestamp": 100.0,
            "rooms": [{"area_id": "salon", "name": "Salon", "floor_id": "rdc"}],
            "nodes": [
                {"id": "sensor.esp32_salon_csi_variance", "entity_id": "sensor.esp32_salon_csi_variance", "area_id": "salon", "floor_id": "rdc", "kind": "csi"},
                {"id": "Prise Salon", "entity_id": "sensor.prise_salon_power", "area_id": "salon", "floor_id": "rdc", "kind": "plug"},
            ],
            "detection_thresholds": {
                "csi_presence_threshold": 0.5,
                "csi_breathing_threshold": 0.4,
                "ftm_delta_threshold_m": 0.4,
                "lqi_delta_threshold": 10.0,
                "plug_power_threshold_w": 25.0,
                "inactivity_timeout_seconds": 0.0,
            },
            # Below threshold (0.3 < 0.5) -> no target spawned
            "csi_samples": {"sensor.esp32_salon_csi_variance": 0.3},
        }
    )
    snap_below = pipeline.step(timestamp=101.0)
    assert snap_below["targets"] == []
    assert snap_below["detection_thresholds"]["csi_presence_threshold"] == 0.5
    assert snap_below["detection_thresholds"]["inactivity_timeout_seconds"] == 0.0

    # Above threshold -> target spawns
    snap_above = pipeline.ingest(
        {"timestamp": 102.0, "csi_samples": {"sensor.esp32_salon_csi_variance": 0.9}}
    )
    assert len(snap_above["targets"]) >= 1

    # Signal drops below threshold with inactivity_timeout_seconds=0.0 -> INSTANT disappearance (same second)
    snap_cleared = pipeline.ingest(
        {"timestamp": 102.5, "csi_samples": {"sensor.esp32_salon_csi_variance": 0.0}}
    )
    assert snap_cleared["targets"] == []

    # Even with inactivity_timeout_seconds=30.0, unavailable_sensors clears immediately (0s)
    pipeline.ingest(
        {
            "timestamp": 200.0,
            "detection_thresholds": {"inactivity_timeout_seconds": 30.0},
            "csi_samples": {"sensor.esp32_salon_csi_variance": 0.9},
        }
    )
    assert len(pipeline.step(timestamp=201.0)["targets"]) >= 1
    snap_unavail = pipeline.ingest(
        {"timestamp": 201.5, "unavailable_sensors": ["sensor.esp32_salon_csi_variance"]}
    )
    assert snap_unavail["targets"] == []


def test_csi_ftm_only_mode_ignores_zigbee_plugs_and_lqi() -> None:
    from echomap_engine.engine import LiveIngestionPipeline

    pipeline = LiveIngestionPipeline()
    snap = pipeline.ingest(
        {
            "timestamp": 100.0,
            "detection_thresholds": {"csi_ftm_only": True, "inactivity_timeout_seconds": 0.0},
            "rooms": [{"area_id": "salon", "name": "Salon", "floor_id": "rdc"}],
            "nodes": [
                {"id": "sensor.esp32_salon_csi_variance", "entity_id": "sensor.esp32_salon_csi_variance", "area_id": "salon", "floor_id": "rdc", "kind": "csi"},
                {"id": "sensor.esp32_cuisine_csi_variance", "entity_id": "sensor.esp32_cuisine_csi_variance", "area_id": "salon", "floor_id": "rdc", "kind": "csi"},
                {"id": "Prise Salon", "entity_id": "sensor.prise_salon_power", "area_id": "salon", "floor_id": "rdc", "kind": "plug"},
            ],
            "lqi_matrix": {"Prise Salon|Prise Cuisine": 180.0},
            "plug_states": [{"entity_id": "sensor.prise_salon_power", "area_id": "salon", "power_w": 120.0}],
            "ftm_distances": {"sensor.esp32_salon_csi_variance|sensor.esp32_cuisine_csi_variance": 4.2},
            "csi_samples": {"sensor.esp32_salon_csi_variance": 0.9},
        }
    )
    node_ids = [n["id"] for n in snap["nodes"]]
    assert "Prise Salon" not in node_ids
    assert set(node_ids) == {
        "sensor.esp32_cuisine_csi_variance",
        "sensor.esp32_salon_csi_variance",
    }
    assert snap["detection_thresholds"]["csi_ftm_only"] is True
    assert len(snap["targets"]) >= 1

    # When CSI stops, plug power (120W) must NOT keep target alive in csi_ftm_only mode.
    snap_clear = pipeline.ingest(
        {"timestamp": 101.0, "csi_samples": {"sensor.esp32_salon_csi_variance": 0.0}}
    )
    assert snap_clear["targets"] == []
