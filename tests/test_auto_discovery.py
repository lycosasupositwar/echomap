"""Unit tests for EchoMap HA auto-discovery, hot entity creation, and DeviceInfo."""

from __future__ import annotations

import asyncio
from pathlib import Path
import types
from typing import Any

import pytest

from custom_components.echomap import async_setup_entry, async_unload_entry, discovery
from custom_components.echomap.binary_sensor import (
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
)
from custom_components.echomap.device_tracker import (
    EchoMapTargetTracker,
    async_setup_entry as async_setup_device_trackers,
)
from custom_components.echomap.discovery import (
    async_discover_ha_context,
    merge_discovery_with_options,
)
from custom_components.echomap.hub import EchoMapHub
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
        added_sensors: list[EchoMapRoomOccupancySensor] = []

        await async_setup_device_trackers(hass, entry, added_trackers.extend)
        await async_setup_binary_sensors(hass, entry, added_sensors.extend)

        # Empty snapshot on startup adds no entities and does not fail.
        hub.ingest_snapshot({"timestamp": 1.0, "rooms": [], "targets": []})
        assert added_trackers == []
        assert added_sensors == []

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
        assert [s.unique_id for s in added_sensors] == ["entry_hot_1_occupancy_salon"]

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
        sensor_uids = [s.unique_id for s in added_sensors]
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

        # Shared DeviceInfo across all 3 platforms.
        expected_device_info = {
            "identifiers": {(DOMAIN, "entry_hot_1")},
            "name": "EchoMap",
            "manufacturer": "EchoMap",
        }
        btn = EchoMapCalibrateButton("entry_hot_1", hub)
        assert dict(added_trackers[0].device_info) == expected_device_info
        assert dict(added_sensors[0].device_info) == expected_device_info
        assert dict(btn.device_info) == expected_device_info

        await hub.async_stop()

    asyncio.run(_run())
