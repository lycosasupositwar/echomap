"""Unit tests for generic resident identity matching, entry doors, empty-house mode, and UI."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import types
from typing import Any

import pytest

from custom_components.echomap import async_setup_entry, async_unload_entry, discovery
from custom_components.echomap.const import (
    CONF_AUTO_DISCOVER,
    CONF_CSI_SENSORS,
    CONF_DETERMINISTIC_ENTITIES,
    CONF_ENGINE_URL,
    CONF_ENTRY_DOOR_SENSORS,
    CONF_TRACKED_PEOPLE,
    DOMAIN,
)
from custom_components.echomap.device_tracker import (
    EchoMapTargetTracker,
    async_setup_entry as async_setup_device_trackers,
)
from custom_components.echomap.discovery import (
    discover_known_people,
    merge_discovery_with_options,
)
from custom_components.echomap.hub import EchoMapHub
from custom_components.echomap.sensor import (
    EchoMapDoorsCountSensor,
    EchoMapEngineModeSensor,
)
from echomap_engine.engine import LiveIngestionPipeline
from echomap_engine.server import EchoMapEngineServer

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CARD_PATH = (
    _REPO_ROOT / "custom_components" / "echomap" / "frontend" / "echomap-card.js"
)


class _FakeState:
    def __init__(
        self,
        entity_id: str,
        state: str,
        attributes: dict[str, Any] | None = None,
        last_changed: datetime | None = None,
    ) -> None:
        self.entity_id = entity_id
        self.state = state
        self.attributes = dict(attributes or {})
        self.last_changed = last_changed


class _FakeStatesManager:
    def __init__(self, states: list[_FakeState] | None = None) -> None:
        self._states = {s.entity_id: s for s in (states or [])}

    def add(self, state: _FakeState) -> None:
        self._states[state.entity_id] = state

    def get(self, entity_id: str) -> _FakeState | None:
        return self._states.get(entity_id)

    def async_all(self, domain_filter: str | None = None) -> list[_FakeState]:
        if domain_filter:
            prefix = f"{domain_filter}."
            return [s for eid, s in self._states.items() if eid.startswith(prefix)]
        return list(self._states.values())


def test_discover_known_people_auto_and_explicit_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discovery, "er", None)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    states = _FakeStatesManager(
        [
            _FakeState(
                "person.alice",
                "home",
                {
                    "friendly_name": "Alice",
                    "device_trackers": ["device_tracker.alice_phone"],
                },
                last_changed=now,
            ),
            _FakeState(
                "person.bob",
                "not_home",
                {
                    "friendly_name": "Bob",
                    "device_trackers": ["device_tracker.bob_phone"],
                },
                last_changed=now,
            ),
            # Technical person without tracker must be ignored by auto-discovery.
            _FakeState(
                "person.mqtt_service",
                "unknown",
                {"friendly_name": "MQTT Service", "device_trackers": []},
            ),
            # EchoMap's own tracker must NEVER be picked up as a resident.
            _FakeState(
                "device_tracker.echomap_person_1",
                "home",
                {"friendly_name": "EchoMap person_1", "source_type": "router", "platform": DOMAIN},
            ),
            # Claimed by person.alice -> must not duplicate.
            _FakeState(
                "device_tracker.alice_phone",
                "home",
                {"friendly_name": "Alice Phone", "source_type": "gps", "platform": "mobile_app"},
            ),
            # Unattached mobile tracker -> picked up as fallback.
            _FakeState(
                "device_tracker.guest_mobile",
                "work",
                {"friendly_name": "Guest Mobile", "source_type": "gps", "platform": "mobile_app"},
            ),
        ]
    )
    hass = types.SimpleNamespace(states=states)

    auto_people = discover_known_people(hass)
    ids = [p["entity_id"] for p in auto_people]
    assert ids == ["device_tracker.guest_mobile", "person.alice", "person.bob"]
    by_id = {p["entity_id"]: p for p in auto_people}
    assert by_id["person.alice"]["name"] == "Alice"
    assert by_id["person.alice"]["state"] == "home"
    assert by_id["person.alice"]["last_changed"] == now.isoformat()
    assert by_id["device_tracker.guest_mobile"]["state"] == "not_home"
    assert "person.mqtt_service" not in by_id
    assert "device_tracker.echomap_person_1" not in by_id

    # Explicit tracked_people uses exact selection while still rejecting echomap_* trackers.
    explicit = discover_known_people(
        hass,
        tracked_people=["person.bob", "device_tracker.echomap_person_1"],
    )
    assert [p["entity_id"] for p in explicit] == ["person.bob"]


def test_entry_door_selection_and_default_fallback(tmp_path: Path) -> None:
    discovered = {
        "rooms": [{"area_id": "entree", "name": "Entrée"}],
        "door_sensors": [
            {"entity_id": "binary_sensor.front_door", "area_id": "entree", "device_class": "door"},
            {"entity_id": "binary_sensor.garage_door", "area_id": "entree", "device_class": "garage_door"},
            {"entity_id": "binary_sensor.salon_window", "area_id": "entree", "device_class": "window"},
        ],
    }

    # Empty entry_door_sensors -> door and garage_door are entry doors, window is excluded.
    default_ctx = merge_discovery_with_options(discovered, entry_door_sensors=[])
    assert default_ctx["entry_door_sensors"] == [
        "binary_sensor.front_door",
        "binary_sensor.garage_door",
    ]
    doors_by_id = {d["entity_id"]: d for d in default_ctx["door_sensors"]}
    assert doors_by_id["binary_sensor.front_door"]["is_entry_door"] is True
    assert doors_by_id["binary_sensor.garage_door"]["is_entry_door"] is True
    assert doors_by_id["binary_sensor.salon_window"]["is_entry_door"] is False

    # Explicit entry_door_sensors (including a custom binary_sensor without device_class):
    # ONLY selected sensors get is_entry_door=True and are registered in deterministic_entities.
    explicit_ctx = merge_discovery_with_options(
        discovered,
        entry_door_sensors=["binary_sensor.custom_gate"],
    )
    assert explicit_ctx["entry_door_sensors"] == ["binary_sensor.custom_gate"]
    exp_by_id = {d["entity_id"]: d for d in explicit_ctx["door_sensors"]}
    assert exp_by_id["binary_sensor.custom_gate"]["is_entry_door"] is True
    assert exp_by_id["binary_sensor.front_door"]["is_entry_door"] is False
    assert exp_by_id["binary_sensor.garage_door"]["is_entry_door"] is False
    assert "binary_sensor.custom_gate" in explicit_ctx["deterministic_entities"]

    # Verify async_setup_entry attaches listeners for selected entry_door_sensors without device_class.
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
            class _EntriesMgr:
                async def async_forward_entry_setups(self, _e: Any, _p: Any) -> None:
                    return None

                async def async_unload_platforms(self, _e: Any, _p: Any) -> bool:
                    return True

            states = _FakeStatesManager(
                [
                    _FakeState("binary_sensor.custom_gate", "off"),
                    _FakeState("person.alice", "home", {"friendly_name": "Alice", "device_trackers": ["device_tracker.alice"]}),
                ]
            )
            hass = types.SimpleNamespace(
                data={},
                states=states,
                http=types.SimpleNamespace(async_register_static_paths=lambda _c: asyncio.sleep(0)),
                bus=types.SimpleNamespace(async_listen=lambda *a: (lambda: None), async_listen_once=lambda *a: (lambda: None)),
                config_entries=_EntriesMgr(),
                config=types.SimpleNamespace(path=lambda *parts: str(tmp_path / parts[-1])),
            )
            entry = types.SimpleNamespace(
                entry_id="entry_door_test",
                data={CONF_ENGINE_URL: f"http://127.0.0.1:{server.bound_port}"},
                options={
                    CONF_AUTO_DISCOVER: False,
                    CONF_ENTRY_DOOR_SENSORS: ["binary_sensor.custom_gate"],
                    CONF_TRACKED_PEOPLE: ["person.alice"],
                    CONF_CSI_SENSORS: ["sensor.salon_csi"],
                },
            )
            assert await async_setup_entry(hass, entry) is True
            await asyncio.sleep(0.1)

            assert any(
                "binary_sensor.custom_gate" in eids
                for eids, _cb in hass.data.get("_tracked_state_listeners", [])
            )
            assert any(
                "person.alice" in eids
                for eids, _cb in hass.data.get("_tracked_state_listeners", [])
            )
            assert pushed[0]["entry_door_sensors"] == ["binary_sensor.custom_gate"]
            assert pushed[0]["door_events"][0]["is_entry_door"] is True
            assert pushed[0]["known_people"][0]["name"] == "Alice"
            assert await async_unload_entry(hass, entry) is True
        finally:
            await server.stop()

    asyncio.run(_run())


def test_identity_matching_rules_single_home_door_entry_and_empty_house() -> None:
    rooms = [
        {
            "area_id": "entree",
            "name": "Entrée",
            "polygon": [[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
        },
        {
            "area_id": "salon",
            "name": "Salon",
            "polygon": [[4.0, 0.0], [9.0, 0.0], [9.0, 4.0], [4.0, 4.0], [4.0, 0.0]],
        },
    ]

    # 1. Rule 1: single resident at home -> single_home binding.
    pipeline = LiveIngestionPipeline(particle_count=120, seed=7)
    snap1 = pipeline.ingest(
        {
            "rooms": rooms,
            "nodes": [
                {"id": "esp_entree", "area_id": "entree"},
                {"id": "esp_salon", "area_id": "salon"},
            ],
            "entry_door_sensors": ["binary_sensor.front_door"],
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "not_home"},
            ],
            "csi_samples": {"sensor.esp_salon_csi": 0.45},
            "timestamp": 100.0,
        }
    )
    assert snap1["house_occupancy_status"] == "occupied_known"
    assert len(snap1["targets"]) == 1
    assert snap1["targets"][0]["display_name"] == "Alice"
    assert snap1["targets"][0]["identity_id"] == "person.alice"
    assert snap1["targets"][0]["identity_source"] == "single_home"

    # 2. Rule 2: non-selected door/window opens -> does NOT bind Bob.
    snap_win = pipeline.ingest(
        {
            "door_events": [
                {"door_id": "binary_sensor.salon_window", "is_open": True, "is_entry_door": False, "area_id": "entree"}
            ],
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "home"},
            ],
            "csi_samples": {
                "sensor.esp_salon_csi": 0.45,
                "sensor.esp_entree_csi": 0.55,
            },
            "timestamp": 120.0,
        }
    )
    assert not any(t.get("identity_id") == "person.bob" for t in snap_win["targets"])

    # Now Bob goes back not_home, selected entry door opens, and Bob arrives within ±120s.
    pipeline.ingest(
        {
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "not_home"},
            ],
            "csi_samples": {"sensor.esp_salon_csi": 0.45, "sensor.esp_entree_csi": 0.0},
            "timestamp": 130.0,
        }
    )
    snap_door = pipeline.ingest(
        {
            "door_events": [
                {
                    "door_id": "binary_sensor.front_door",
                    "is_open": True,
                    "is_entry_door": True,
                    "area_id": "entree",
                    "position": [1.5, 2.0],
                }
            ],
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "home"},
            ],
            "csi_samples": {
                "sensor.esp_salon_csi": 0.45,
                "sensor.esp_entree_csi": 0.65,
            },
            "timestamp": 150.0,
        }
    )
    bob_targets = [t for t in snap_door["targets"] if t.get("identity_id") == "person.bob"]
    assert len(bob_targets) == 1
    assert bob_targets[0]["display_name"] == "Bob"
    assert bob_targets[0]["identity_source"] == "door_entry"

    # 3. Rule 3: "unknown" must NEVER trigger all_residents_away / empty_confirmed.
    empty_pipeline = LiveIngestionPipeline(particle_count=100, seed=9)
    snap_unknown = empty_pipeline.ingest(
        {
            "rooms": rooms,
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "not_home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "unknown"},
            ],
            "csi_samples": {"sensor.esp_salon_csi": 0.12},
            "timestamp": 200.0,
        }
    )
    assert snap_unknown["house_occupancy_status"] != "empty_confirmed"
    assert len(snap_unknown["targets"]) == 1  # Not suppressed by all_residents_away

    # When ALL residents are confirmed not_home: weak RF noise (0.12 -> intensity 0.48 < 0.8) is filtered -> empty_confirmed.
    strict_pipeline = LiveIngestionPipeline(particle_count=100, seed=9)
    snap_empty = strict_pipeline.ingest(
        {
            "rooms": rooms,
            "known_people": [
                {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "not_home"},
                {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "not_home"},
            ],
            "csi_samples": {"sensor.esp_salon_csi": 0.12},
            "timestamp": 210.0,
        }
    )
    assert snap_empty["targets"] == []
    assert snap_empty["house_occupancy_status"] == "empty_confirmed"

    # Strong confirmed motion (0.75 -> intensity 3.0 >= 0.8) while all residents are not_home -> unknown_presence.
    snap_intruder = strict_pipeline.ingest(
        {
            "csi_samples": {"sensor.esp_salon_csi": 0.75},
            "timestamp": 212.0,
        }
    )
    assert len(snap_intruder["targets"]) == 1
    assert snap_intruder["targets"][0]["display_name"] is None
    assert snap_intruder["house_occupancy_status"] == "unknown_presence"


def test_ha_entities_and_card_resident_pills_and_display_name(tmp_path: Path) -> None:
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
        entry = types.SimpleNamespace(entry_id="entry_ident_1", options={})
        hass.data[DOMAIN] = {"entries": {entry.entry_id: {"hub": hub, "unsubs": []}}, "hub": hub}

        trackers: list[EchoMapTargetTracker] = []
        await async_setup_device_trackers(hass, entry, trackers.extend)
        hub.ingest_snapshot(
            {
                "timestamp": 1.0,
                "mode": "live",
                "known_people": [
                    {"id": "person.alice", "entity_id": "person.alice", "name": "Alice", "state": "home"},
                    {"id": "person.bob", "entity_id": "person.bob", "name": "Bob", "state": "not_home"},
                ],
                "entry_door_sensors": ["binary_sensor.front_door"],
                "house_occupancy_status": "occupied_known",
                "targets": [
                    {
                        "id": "person_1",
                        "display_name": "Alice",
                        "identity_id": "person.alice",
                        "identity_source": "door_entry",
                        "x": 2.0,
                        "y": 1.5,
                    }
                ],
            }
        )

        assert len(trackers) == 1
        attrs = trackers[0].extra_state_attributes
        assert attrs["display_name"] == "Alice"
        assert attrs["identity_id"] == "person.alice"
        assert attrs["identity_source"] == "door_entry"

        mode_sensor = EchoMapEngineModeSensor(entry.entry_id, hub)
        doors_sensor = EchoMapDoorsCountSensor(entry.entry_id, hub)
        assert mode_sensor.extra_state_attributes["residents_home"] == ["Alice"]
        assert mode_sensor.extra_state_attributes["entry_door_sensors"] == ["binary_sensor.front_door"]
        assert mode_sensor.extra_state_attributes["house_occupancy_status"] == "occupied_known"
        assert doors_sensor.extra_state_attributes["entry_door_sensors"] == ["binary_sensor.front_door"]

        await hub.async_stop()

    asyncio.run(_run())

    js_src = _CARD_PATH.read_text(encoding="utf-8")
    for ui_token in (
        "residents-bar",
        "resident-pill",
        "resident-dot",
        "known_people",
        "_renderResidentsBar(",
        "target.display_name",
    ):
        assert ui_token in js_src
