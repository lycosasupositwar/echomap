"""Unit tests for EchoMap Phase 5 Lot 1 (ConfigFlow, HA entities, events, hassfest)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import types
from typing import Any

import pytest

from custom_components.echomap import (
    CONFIG_SCHEMA,
    async_reload_entry,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.echomap.binary_sensor import (
    EchoMapRoomOccupancySensor,
    async_setup_entry as async_setup_binary_sensors,
)
from custom_components.echomap.config_flow import (
    AbortFlow,
    EchoMapConfigFlow,
    EchoMapOptionsFlow,
)
from custom_components.echomap.const import (
    CONF_AUTO_DISCOVER,
    CONF_CSI_BREATHING_THRESHOLD,
    CONF_CSI_FTM_ONLY,
    CONF_CSI_PRESENCE_THRESHOLD,
    CONF_CSI_SENSORS,
    CONF_DETERMINISTIC_ENTITIES,
    CONF_ENGINE_URL,
    CONF_ENTRY_DOOR_SENSORS,
    CONF_EXCLUDED_ENTITIES,
    CONF_FTM_DELTA_THRESHOLD_M,
    CONF_INACTIVITY_TIMEOUT_SECONDS,
    CONF_LQI_DELTA_THRESHOLD,
    CONF_PLUG_POWER_THRESHOLD_W,
    CONF_POLL_INTERVAL,
    CONF_ROOM_ENTITIES,
    CONF_TRACKED_PEOPLE,
    DATA_DETERMINISTIC_UNSUB,
    DEFAULT_CSI_BREATHING_THRESHOLD,
    DEFAULT_CSI_PRESENCE_THRESHOLD,
    DEFAULT_FTM_DELTA_THRESHOLD_M,
    DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
    DEFAULT_LQI_DELTA_THRESHOLD,
    DEFAULT_PLUG_POWER_THRESHOLD_W,
    DATA_ENTRIES,
    DATA_FRONTEND_REGISTERED,
    DATA_HUB,
    DATA_WS_REGISTERED,
    DEFAULT_ENGINE_URL,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DOMAIN,
    EVENT_ZONE_CROSSED,
    FRONTEND_CARD_URL,
    PLATFORMS,
)
from custom_components.echomap.device_tracker import (
    EchoMapTargetTracker,
    async_setup_entry as async_setup_device_trackers,
)
from custom_components.echomap.hub import EchoMapHub
from custom_components.echomap.sensor import (
    EchoMapNodesCountSensor,
    async_setup_entry as async_setup_sensors,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CC_DIR = _REPO_ROOT / "custom_components" / "echomap"
_BUNDLED_DIR = _REPO_ROOT / "echomap_engine" / "bundled_integration" / "echomap"


class _FakeHttp:
    def __init__(self) -> None:
        self.registered_paths: list[Any] = []

    async def async_register_static_paths(self, configs: list[Any]) -> None:
        self.registered_paths.extend(configs)


class _FakeBus:
    def __init__(self) -> None:
        self.fired: list[tuple[str, dict[str, Any]]] = []
        self.once_listeners: list[tuple[str, Any]] = []

    def async_fire(self, event_type: str, event_data: dict[str, Any]) -> None:
        self.fired.append((event_type, dict(event_data)))

    def async_listen_once(self, event_type: str, listener: Any) -> Any:
        record = (event_type, listener)
        self.once_listeners.append(record)

        def _unsub() -> None:
            if record in self.once_listeners:
                self.once_listeners.remove(record)

        return _unsub


class _FakeConfigEntry:
    def __init__(
        self,
        *,
        entry_id: str = "entry_1",
        unique_id: str | None = "http://127.0.0.1:8765",
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> None:
        self.entry_id = entry_id
        self.unique_id = unique_id
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.update_listeners: list[Any] = []
        self.unload_callbacks: list[Any] = []

    def add_update_listener(self, listener: Any) -> Any:
        self.update_listeners.append(listener)

        def _unsub() -> None:
            if listener in self.update_listeners:
                self.update_listeners.remove(listener)

        return _unsub

    def async_on_unload(self, callback: Any) -> None:
        self.unload_callbacks.append(callback)


class _FakeConfigEntriesManager:
    def __init__(self, entries: list[_FakeConfigEntry] | None = None) -> None:
        self.entries: list[_FakeConfigEntry] = list(entries or [])
        self.forwarded: list[tuple[str, tuple[str, ...]]] = []
        self.unloaded: list[tuple[str, tuple[str, ...]]] = []
        self.reloaded: list[str] = []

    def async_entries(self, domain: str | None = None) -> list[_FakeConfigEntry]:
        return list(self.entries)

    async def async_forward_entry_setups(
        self, entry: _FakeConfigEntry, platforms: tuple[str, ...]
    ) -> None:
        self.forwarded.append((entry.entry_id, tuple(platforms)))

    async def async_unload_platforms(
        self, entry: _FakeConfigEntry, platforms: tuple[str, ...]
    ) -> bool:
        self.unloaded.append((entry.entry_id, tuple(platforms)))
        return True

    async def async_reload(self, entry_id: str) -> None:
        self.reloaded.append(entry_id)


class _FakeHass:
    def __init__(self, entries: list[_FakeConfigEntry] | None = None) -> None:
        self.data: dict[str, Any] = {}
        self.http = _FakeHttp()
        self.bus = _FakeBus()
        self.config_entries = _FakeConfigEntriesManager(entries)
        self.config = types.SimpleNamespace(path=lambda *parts: "")


def _collect_leaf_keys(node: Any, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            full = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                keys.update(_collect_leaf_keys(value, full))
            else:
                keys.add(full)
    return keys


def test_config_flow_defaults_validation_creation_and_duplicate_abort() -> None:
    async def _run() -> None:
        assert DEFAULT_ENGINE_URL == "http://127.0.0.1:8765"
        flow = EchoMapConfigFlow()
        flow.hass = _FakeHass()

        # Initial empty step renders user form with defaults.
        form = await flow.async_step_user(None)
        assert form["type"] == "form"
        assert form["step_id"] == "user"
        assert form["errors"] == {}
        assert form["data_schema"][CONF_ENGINE_URL] == "http://127.0.0.1:8765"
        assert form["data_schema"][CONF_POLL_INTERVAL] == DEFAULT_POLL_INTERVAL_SECONDS

        # Invalid URL returns invalid_url error.
        bad_url = await flow.async_step_user(
            {CONF_ENGINE_URL: "ftp://invalid", CONF_POLL_INTERVAL: 0.25}
        )
        assert bad_url["type"] == "form"
        assert bad_url["errors"] == {"base": "invalid_url"}

        # Invalid poll interval returns invalid_poll_interval error.
        bad_poll = await flow.async_step_user(
            {CONF_ENGINE_URL: "http://127.0.0.1:8765", CONF_POLL_INTERVAL: 99.0}
        )
        assert bad_poll["type"] == "form"
        assert bad_poll["errors"] == {"base": "invalid_poll_interval"}

        # Valid submission normalizes URL and creates entry.
        created = await flow.async_step_user(
            {CONF_ENGINE_URL: " http://127.0.0.1:8765/ ", CONF_POLL_INTERVAL: "0.5"}
        )
        assert created["type"] == "create_entry"
        assert created["title"] == "EchoMap (http://127.0.0.1:8765)"
        assert created["data"] == {
            CONF_ENGINE_URL: "http://127.0.0.1:8765",
            CONF_POLL_INTERVAL: 0.5,
        }

        # Duplicate unique_id triggers already_configured abort.
        dup_flow = EchoMapConfigFlow()
        dup_flow.hass = _FakeHass(
            entries=[_FakeConfigEntry(unique_id="http://127.0.0.1:8765")]
        )
        with pytest.raises(AbortFlow) as exc_info:
            await dup_flow.async_step_user(
                {CONF_ENGINE_URL: "http://127.0.0.1:8765", CONF_POLL_INTERVAL: 0.25}
            )
        assert exc_info.value.reason == "already_configured"

    asyncio.run(_run())


def test_options_flow_init_validation_and_normalization() -> None:
    async def _run() -> None:
        entry = _FakeConfigEntry(
            data={
                CONF_ENGINE_URL: "http://127.0.0.1:8765",
                CONF_POLL_INTERVAL: 0.25,
            },
            options={
                CONF_ROOM_ENTITIES: ["salon"],
                CONF_DETERMINISTIC_ENTITIES: ["binary_sensor.front_door"],
                CONF_CSI_SENSORS: ["sensor.esp_salon_csi"],
            },
        )
        options_flow = EchoMapConfigFlow.async_get_options_flow(entry)
        assert isinstance(options_flow, EchoMapOptionsFlow)

        init_form = await options_flow.async_step_init(None)
        assert init_form["type"] == "form"
        assert init_form["step_id"] == "init"
        assert init_form["errors"] == {}

        bad_options = await options_flow.async_step_init({CONF_POLL_INTERVAL: 0.001})
        assert bad_options["type"] == "form"
        assert bad_options["errors"] == {"base": "invalid_poll_interval"}

        saved = await options_flow.async_step_init(
            {
                CONF_POLL_INTERVAL: "0.2",
                CONF_ROOM_ENTITIES: "salon, cuisine, salon ",
                CONF_DETERMINISTIC_ENTITIES: [
                    " binary_sensor.door_1 ",
                    "switch.tv_plug",
                    "binary_sensor.door_1",
                ],
                CONF_CSI_SENSORS: ["sensor.esp32_1", ""],
            }
        )
        assert saved["type"] == "create_entry"
        assert saved["data"] == {
            CONF_POLL_INTERVAL: 0.2,
            CONF_AUTO_DISCOVER: True,
            CONF_CSI_FTM_ONLY: False,
            CONF_EXCLUDED_ENTITIES: [],
            CONF_ROOM_ENTITIES: ["salon", "cuisine"],
            CONF_DETERMINISTIC_ENTITIES: [
                "binary_sensor.door_1",
                "switch.tv_plug",
            ],
            CONF_CSI_SENSORS: ["sensor.esp32_1"],
            CONF_ENTRY_DOOR_SENSORS: [],
            CONF_TRACKED_PEOPLE: [],
            CONF_CSI_PRESENCE_THRESHOLD: DEFAULT_CSI_PRESENCE_THRESHOLD,
            CONF_CSI_BREATHING_THRESHOLD: DEFAULT_CSI_BREATHING_THRESHOLD,
            CONF_FTM_DELTA_THRESHOLD_M: DEFAULT_FTM_DELTA_THRESHOLD_M,
            CONF_LQI_DELTA_THRESHOLD: DEFAULT_LQI_DELTA_THRESHOLD,
            CONF_PLUG_POWER_THRESHOLD_W: DEFAULT_PLUG_POWER_THRESHOLD_W,
            CONF_INACTIVITY_TIMEOUT_SECONDS: DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
        }

    asyncio.run(_run())


def test_integration_lifecycle_setup_and_unload() -> None:
    async def _run() -> None:
        assert CONFIG_SCHEMA == {DOMAIN: "config_entry_only"}

        hass = _FakeHass()
        assert await async_setup(hass, {}) is True
        assert hass.data[DOMAIN][DATA_FRONTEND_REGISTERED] is True
        assert hass.data[DOMAIN][DATA_WS_REGISTERED] is True
        assert hass.data["_extra_js_urls"] == [FRONTEND_CARD_URL]
        assert len(hass.http.registered_paths) == 1
        assert len(hass.data["_ws_commands"]) == 2

        entry = _FakeConfigEntry(
            entry_id="echomap_entry_1",
            data={
                CONF_ENGINE_URL: "http://127.0.0.1:8765",
                CONF_POLL_INTERVAL: 0.25,
            },
            options={
                CONF_POLL_INTERVAL: 0.15,
                CONF_DETERMINISTIC_ENTITIES: [
                    "binary_sensor.porte_entree",
                    "sensor.prise_tv_power",
                ],
            },
        )
        assert await async_setup_entry(hass, entry) is True
        assert hass.data[DOMAIN]["phase"] == 5
        assert hass.config_entries.forwarded == [("echomap_entry_1", PLATFORMS)]

        hub = hass.data[DOMAIN][DATA_HUB]
        assert hub.engine_url == "http://127.0.0.1:8765"
        assert hub.poll_interval_s == pytest.approx(0.15)
        assert len(hass.data["_tracked_state_listeners"]) == 1
        assert len(hass.data[DOMAIN][DATA_DETERMINISTIC_UNSUB]) == 1

        await async_reload_entry(hass, entry)
        assert hass.config_entries.reloaded == ["echomap_entry_1"]

        assert await async_unload_entry(hass, entry) is True
        assert hass.config_entries.unloaded == [("echomap_entry_1", PLATFORMS)]
        assert DATA_HUB not in hass.data[DOMAIN]
        assert hass.data[DOMAIN][DATA_ENTRIES] == {}
        assert hass.data["_tracked_state_listeners"] == []
        assert hass.data[DOMAIN][DATA_DETERMINISTIC_UNSUB] == []

    asyncio.run(_run())


def test_device_tracker_and_binary_sensor_updates(tmp_path: Path) -> None:
    async def _run() -> None:
        hass = _FakeHass()
        hub = EchoMapHub(
            hass,
            engine_url="http://127.0.0.1:8765",
            poll_interval_s=0.25,
            layout_storage_path=tmp_path / "layout.json",
        )
        entry = _FakeConfigEntry(
            entry_id="entry_entities",
            options={CONF_ROOM_ENTITIES: ["couloir"]},
        )
        hass.data[DOMAIN] = {
            DATA_HUB: hub,
            DATA_ENTRIES: {entry.entry_id: {"hub": hub, "unsubs": []}},
        }

        added_trackers: list[EchoMapTargetTracker] = []
        added_sensors: list[EchoMapRoomOccupancySensor] = []
        added_diag_sensors: list[Any] = []

        await async_setup_device_trackers(hass, entry, added_trackers.extend)
        await async_setup_binary_sensors(hass, entry, added_sensors.extend)
        await async_setup_sensors(hass, entry, added_diag_sensors.extend)

        nodes_sensor = next(
            s for s in added_diag_sensors if isinstance(s, EchoMapNodesCountSensor)
        )
        assert nodes_sensor.extra_state_attributes["detections_by_sensor"] == {}

        # Configured room entity is created upfront before first snapshot.
        occ_sensors = [
            s for s in added_sensors if isinstance(s, EchoMapRoomOccupancySensor)
        ]
        assert [s.extra_state_attributes["area_id"] for s in occ_sensors] == ["couloir"]
        assert occ_sensors[0].is_on is False

        snapshot_1 = {
            "timestamp": 1000.0,
            "rooms": [
                {
                    "area_id": "salon",
                    "name": "Salon",
                    "subzones": [{"subzone_id": "salon_canape", "name": "Canapé"}],
                },
                {"area_id": "cuisine", "name": "Cuisine"},
            ],
            "targets": [
                {
                    "id": "person_1",
                    "x": 2.4,
                    "y": 1.8,
                    "z": 0.0,
                    "floor_id": "rdc",
                    "accuracy_m": 0.75,
                    "state": "moving",
                    "area_id": "salon",
                    "subzone_id": "salon_canape",
                    "detected_by": ["esp_salon_1", "prise_tele"],
                    "primary_sensor": "esp_salon_1",
                },
                {
                    "id": "person_2",
                    "x": 8.1,
                    "y": 2.2,
                    "z": 0.0,
                    "floor_id": "rdc",
                    "accuracy_m": 1.1,
                    "state": "static",
                    "area_id": "cuisine",
                    "detected_by": ["prise_cuisine"],
                    "primary_sensor": "prise_cuisine",
                },
            ],
        }
        hub.ingest_snapshot(snapshot_1)

        # Two trackers created with exact spatial & sensor attributes, and home state.
        trackers_by_id = {t.extra_state_attributes["target_id"]: t for t in added_trackers}
        assert set(trackers_by_id.keys()) == {"person_1", "person_2"}
        write_calls: dict[str, int] = {"person_1": 0, "person_2": 0}
        for tid, tracker in trackers_by_id.items():
            tracker.hass = hass

            def _spy_write(target_id: str = tid) -> None:
                write_calls[target_id] += 1

            tracker.async_write_ha_state = _spy_write  # type: ignore[method-assign]

        p1 = trackers_by_id["person_1"]
        assert p1.unique_id == "entry_entities_tracker_person_1"
        assert p1.source_type == "router"
        assert p1.location_name == "home"
        assert p1.extra_state_attributes == {
            "target_id": "person_1",
            "display_name": None,
            "identity_id": None,
            "identity_source": None,
            "x": 2.4,
            "y": 1.8,
            "z": 0.0,
            "floor_id": "rdc",
            "area_id": "salon",
            "accuracy_m": 0.75,
            "state": "moving",
            "detected_by": ["esp_salon_1", "prise_tele"],
            "primary_sensor": "esp_salon_1",
        }
        assert nodes_sensor.extra_state_attributes["detections_by_sensor"] == {
            "esp_salon_1": ["person_1"],
            "prise_cuisine": ["person_2"],
            "prise_tele": ["person_1"],
        }

        # Occupancy sensors cover configured rooms, snapshot rooms, and subzones.
        sensors_by_area = {
            s.extra_state_attributes["area_id"]: s
            for s in added_sensors
            if isinstance(s, EchoMapRoomOccupancySensor)
        }
        assert set(sensors_by_area.keys()) == {
            "couloir",
            "salon",
            "salon_canape",
            "cuisine",
        }
        assert sensors_by_area["salon"].device_class == "occupancy"
        assert sensors_by_area["salon"].is_on is True
        assert sensors_by_area["salon"].extra_state_attributes["occupants"] == ["person_1"]
        assert sensors_by_area["salon_canape"].is_on is True
        assert sensors_by_area["cuisine"].is_on is True
        assert sensors_by_area["couloir"].is_on is False

        # Second snapshot: person_1 stays active even with area_id=None (still "home"); person_2 leaves.
        snapshot_2 = {
            "timestamp": 1001.0,
            "rooms": snapshot_1["rooms"],
            "targets": [
                {
                    "id": "person_1",
                    "x": 7.9,
                    "y": 3.0,
                    "z": 0.0,
                    "floor_id": "rdc",
                    "accuracy_m": 0.65,
                    "state": "static",
                    "area_id": "cuisine",
                    "detected_by": ["prise_cuisine", "esp_cuisine_1"],
                    "primary_sensor": "prise_cuisine",
                }
            ],
        }
        hub.ingest_snapshot(snapshot_2)

        assert p1.location_name == "home"
        assert p1.extra_state_attributes["x"] == 7.9
        assert p1.extra_state_attributes["area_id"] == "cuisine"
        assert p1.extra_state_attributes["state"] == "static"
        assert p1.extra_state_attributes["detected_by"] == ["prise_cuisine", "esp_cuisine_1"]
        assert p1.extra_state_attributes["primary_sensor"] == "prise_cuisine"
        assert trackers_by_id["person_2"].extra_state_attributes["state"] == "absent"
        assert trackers_by_id["person_2"].extra_state_attributes["detected_by"] == []
        assert trackers_by_id["person_2"].extra_state_attributes["primary_sensor"] is None
        assert trackers_by_id["person_2"].location_name == "not_home"
        assert write_calls["person_1"] == 1
        assert write_calls["person_2"] == 1
        assert nodes_sensor.extra_state_attributes["detections_by_sensor"] == {
            "esp_cuisine_1": ["person_1"],
            "prise_cuisine": ["person_1"],
        }

        assert sensors_by_area["salon"].is_on is False
        assert sensors_by_area["salon"].extra_state_attributes["occupant_count"] == 0
        assert sensors_by_area["salon_canape"].is_on is False
        assert sensors_by_area["cuisine"].is_on is True
        assert sensors_by_area["cuisine"].extra_state_attributes["occupants"] == ["person_1"]

        # Third snapshot: person_1 active with area_id=None -> still "home"; then empty targets -> "not_home".
        hub.ingest_snapshot(
            {
                "timestamp": 1002.0,
                "rooms": snapshot_1["rooms"],
                "targets": [
                    {
                        "id": "person_1",
                        "x": 5.0,
                        "y": 2.0,
                        "accuracy_m": 0.8,
                        "state": "moving",
                        "area_id": None,
                        "detected_by": ["esp_salon_2"],
                        "primary_sensor": "esp_salon_2",
                    }
                ],
            }
        )
        assert p1.location_name == "home"
        assert nodes_sensor.extra_state_attributes["detections_by_sensor"] == {
            "esp_salon_2": ["person_1"]
        }

        hub.ingest_snapshot({"timestamp": 1003.0, "rooms": snapshot_1["rooms"], "targets": []})
        assert p1.location_name == "not_home"
        assert p1.extra_state_attributes["state"] == "absent"
        assert p1.extra_state_attributes["detected_by"] == []
        assert p1.extra_state_attributes["primary_sensor"] is None
        assert write_calls["person_1"] == 3
        assert nodes_sensor.extra_state_attributes["detections_by_sensor"] == {}

        await hub.async_stop()

    asyncio.run(_run())


def test_zone_crossed_event_emission_for_rooms_and_subzones(tmp_path: Path) -> None:
    hass = _FakeHass()
    hub = EchoMapHub(
        hass,
        engine_url="http://127.0.0.1:8765",
        poll_interval_s=0.25,
        layout_storage_path=tmp_path / "layout.json",
    )

    # Initial discovery must not fire a crossing event.
    hub.ingest_snapshot(
        {
            "timestamp": 10.0,
            "targets": [{"id": "person_1", "area_id": "salon"}],
        }
    )
    assert hass.bus.fired == []

    # Staying in the same zone fires nothing.
    hub.ingest_snapshot(
        {
            "timestamp": 10.5,
            "targets": [{"id": "person_1", "area_id": "salon"}],
        }
    )
    assert hass.bus.fired == []

    # Entering a subzone emits echomap_zone_crossed.
    hub.ingest_snapshot(
        {
            "timestamp": 11.0,
            "targets": [
                {"id": "person_1", "area_id": "salon", "subzone_id": "salon_bureau"}
            ],
        }
    )
    assert len(hass.bus.fired) == 1
    assert hass.bus.fired[0] == (
        EVENT_ZONE_CROSSED,
        {
            "target_id": "person_1",
            "from_area": "salon",
            "to_area": "salon_bureau",
            "timestamp": 11.0,
        },
    )

    # Crossing into another room emits echomap_zone_crossed with previous subzone.
    hub.ingest_snapshot(
        {
            "timestamp": 12.25,
            "targets": [{"id": "person_1", "area_id": "cuisine"}],
        }
    )
    assert len(hass.bus.fired) == 2
    assert hass.bus.fired[1] == (
        EVENT_ZONE_CROSSED,
        {
            "target_id": "person_1",
            "from_area": "salon_bureau",
            "to_area": "cuisine",
            "timestamp": 12.25,
        },
    )


def test_hassfest_manifest_translations_and_bundle_parity() -> None:
    manifest = json.loads((_CC_DIR / "manifest.json").read_text(encoding="utf-8"))
    manifest_keys = list(manifest.keys())
    assert manifest_keys[:2] == ["domain", "name"]
    assert manifest_keys[2:] == sorted(manifest_keys[2:])
    assert manifest["domain"] == DOMAIN
    assert manifest["config_flow"] is True

    strings = json.loads((_CC_DIR / "strings.json").read_text(encoding="utf-8"))
    fr_translations = json.loads(
        (_CC_DIR / "translations" / "fr.json").read_text(encoding="utf-8")
    )
    assert _collect_leaf_keys(strings) == _collect_leaf_keys(fr_translations)

    # Cross-check step_ids, errors, aborts, and field names referenced by config_flow.py.
    config_flow_src = (_CC_DIR / "config_flow.py").read_text(encoding="utf-8")
    assert set(strings["config"]["step"].keys()) == {"user"}
    assert set(strings["options"]["step"].keys()) == {"init"}
    assert 'step_id="user"' in config_flow_src
    assert 'step_id="init"' in config_flow_src

    assert set(strings["config"]["step"]["user"]["data"].keys()) == {
        CONF_ENGINE_URL,
        CONF_POLL_INTERVAL,
    }
    assert set(strings["options"]["step"]["init"]["data"].keys()) == {
        CONF_POLL_INTERVAL,
        CONF_AUTO_DISCOVER,
        CONF_CSI_FTM_ONLY,
        CONF_EXCLUDED_ENTITIES,
        CONF_ROOM_ENTITIES,
        CONF_DETERMINISTIC_ENTITIES,
        CONF_CSI_SENSORS,
        CONF_ENTRY_DOOR_SENSORS,
        CONF_TRACKED_PEOPLE,
        CONF_CSI_PRESENCE_THRESHOLD,
        CONF_CSI_BREATHING_THRESHOLD,
        CONF_FTM_DELTA_THRESHOLD_M,
        CONF_LQI_DELTA_THRESHOLD,
        CONF_PLUG_POWER_THRESHOLD_W,
        CONF_INACTIVITY_TIMEOUT_SECONDS,
    }

    referenced_errors = set(
        re.findall(r'errors\["base"\]\s*=\s*"([^"]+)"', config_flow_src)
    )
    declared_errors = set(strings["config"]["error"].keys()) | set(
        strings["options"]["error"].keys()
    )
    assert referenced_errors == declared_errors

    referenced_aborts = set(re.findall(r'AbortFlow\("([^"]+)"\)', config_flow_src))
    assert "already_configured" in referenced_aborts
    assert set(strings["config"]["abort"].keys()) == {"already_configured"}

    # Full directory parity between custom_components/echomap and bundled_integration/echomap.
    assert _BUNDLED_DIR.is_dir()
    src_files = {
        p.relative_to(_CC_DIR).as_posix(): p.read_bytes()
        for p in _CC_DIR.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    dst_files = {
        p.relative_to(_BUNDLED_DIR).as_posix(): p.read_bytes()
        for p in _BUNDLED_DIR.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert src_files == dst_files
