"""Unit and release tests for EchoMap Phase 5 Lot 2 (calibration, Docker net, README)."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import re
import types
from typing import Any
from urllib import error as urllib_error, request as urllib_request

import pytest

from custom_components.echomap.button import (
    EchoMapCalibrateButton,
    async_setup_entry as async_setup_buttons,
)
from custom_components.echomap.const import DOMAIN, PLATFORMS
from custom_components.echomap.hub import EchoMapHub
from echomap_engine.calibration import CalibrationManager
from echomap_engine.engine import compute_map_snapshot
from echomap_engine.map_solver import (
    align_positions_procrustes,
    build_spatial_map,
    solve_node_positions,
)
from echomap_engine.server import EchoMapEngineServer

_REPO_ROOT = Path(__file__).resolve().parents[1]
_ENGINE_DIR = _REPO_ROOT / "echomap_engine"
_CC_DIR = _REPO_ROOT / "custom_components" / "echomap"
_BUNDLED_DIR = _ENGINE_DIR / "bundled_integration" / "echomap"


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


class _FakeBus:
    def __init__(self) -> None:
        self.listeners: dict[str, list[Any]] = {}

    def async_listen(self, event_type: str, callback: Any) -> Any:
        self.listeners.setdefault(event_type, []).append(callback)

        def _unsub() -> None:
            lst = self.listeners.get(event_type, [])
            if callback in lst:
                lst.remove(callback)

        return _unsub


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.bus = _FakeBus()
        self.config = types.SimpleNamespace(path=lambda *parts: "")


class _FakeConfigEntry:
    def __init__(self, entry_id: str = "entry_cal_1") -> None:
        self.entry_id = entry_id
        self.data: dict[str, Any] = {}
        self.options: dict[str, Any] = {}


def test_calibration_manager_auto_manual_and_disturber_masking() -> None:
    mgr = CalibrationManager(
        night_start_hour=2,
        night_end_hour=5,
        quiet_motion_threshold=0.08,
        min_auto_interval_s=3600.0,
        ema_alpha=0.5,
        disturber_zone_map={"fan.salon": ["link_salon"]},
    )

    # Auto trigger works when all persons are away or during quiet night hours.
    assert mgr.should_auto_calibrate(all_persons_away=True, now=1000.0) == "all_away"
    assert (
        mgr.should_auto_calibrate(local_hour=3, motion_level=0.02, now=1000.0)
        == "nocturnal_quiet"
    )
    assert (
        mgr.should_auto_calibrate(local_hour=3, motion_level=0.4, now=1000.0) is None
    )

    # Manual calibration initializes CSI & LQI baselines.
    res1 = mgr.calibrate(
        csi_samples={"link_salon": 0.2, "link_cuisine": 0.1},
        lqi_samples={("n1", "n2"): 200.0},
        reason="manual",
        timestamp=1000.0,
    )
    assert res1["status"] == "calibrated"
    assert res1["timestamp"] == 1000.0
    assert res1["calibration_count"] == 1
    assert mgr.csi_baseline == {"link_salon": 0.2, "link_cuisine": 0.1}
    assert mgr.lqi_baseline == {("n1", "n2"): 200.0}

    # Cooldown prevents immediate auto-recalibration.
    assert mgr.should_auto_calibrate(all_persons_away=True, now=1500.0) is None
    assert mgr.should_auto_calibrate(all_persons_away=True, now=4700.0) == "all_away"

    # Activating fan.salon temporarily masks link_salon without touching link_cuisine.
    assert mgr.update_disturber_state("fan.salon", "on") is True
    assert mgr.is_link_masked("link_salon") is True
    assert mgr.is_link_masked("link_cuisine") is False

    adjusted = mgr.apply_csi_baseline({"link_salon": 0.9, "link_cuisine": 0.35})
    assert adjusted["link_salon"] == 0.0
    assert adjusted["link_cuisine"] == pytest.approx(0.25)

    res2 = mgr.calibrate(
        csi_samples={"link_salon": 0.9, "link_cuisine": 0.3},
        reason="all_away",
        timestamp=4700.0,
    )
    assert res2["csi_links_updated"] == 1
    assert res2["masked_disturbers"] == ["fan.salon"]
    assert mgr.csi_baseline["link_salon"] == pytest.approx(0.2)
    assert mgr.csi_baseline["link_cuisine"] == pytest.approx(0.2)

    # Turning off the fan restores link_salon.
    assert mgr.update_disturber_state("fan.salon", "off") is False
    assert mgr.is_link_masked("link_salon") is False

    # Global climate disturber blocks auto-calibration while active.
    assert mgr.update_disturber_state("climate.living_room", "cool") is True
    assert mgr.should_auto_calibrate(all_persons_away=True, now=9000.0) is None


def test_engine_post_calibrate_endpoint(tmp_path: Path) -> None:
    async def _run() -> None:
        mgr = CalibrationManager()
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_calibrate=lambda payload: mgr.calibrate(
                reason=str(payload.get("reason", "manual"))
            ),
        )
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"
        try:
            status_get, body_get = await asyncio.to_thread(
                _http_json, f"{base_url}/calibrate", method="GET"
            )
            assert status_get == 405
            assert body_get["error"] == "method_not_allowed"

            status_bad, body_bad = await asyncio.to_thread(
                _http_json,
                f"{base_url}/calibrate",
                method="POST",
                raw_body=b"{not-json",
            )
            assert status_bad == 400
            assert body_bad["error"] == "invalid_json"

            status_ok, body_ok = await asyncio.to_thread(
                _http_json,
                f"{base_url}/calibrate",
                method="POST",
                payload={"reason": "manual_test"},
            )
            assert status_ok == 200
            assert body_ok["status"] == "calibrated"
            assert body_ok["reason"] == "manual_test"
            assert isinstance(body_ok["timestamp"], (int, float))
            assert body_ok["calibration_count"] == 1
        finally:
            await server.stop()

    asyncio.run(_run())


def test_button_entity_and_person_away_auto_recalibration(tmp_path: Path) -> None:
    async def _run() -> None:
        mgr = CalibrationManager()
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_calibrate=lambda payload: mgr.calibrate(
                reason=str(payload.get("reason", "manual"))
            ),
        )
        await server.start()
        try:
            hass = _FakeHass()
            hub = EchoMapHub(
                hass,
                engine_url=f"http://127.0.0.1:{server.bound_port}",
                auto_calibration_cooldown_s=3600.0,
                layout_storage_path=tmp_path / "ha_layout.json",
            )
            entry = _FakeConfigEntry()
            hass.data[DOMAIN] = {entry.entry_id: {}}
            hass.data[DOMAIN] = {"entries": {entry.entry_id: {"hub": hub}}, "hub": hub}

            assert "button" in PLATFORMS
            added_buttons: list[EchoMapCalibrateButton] = []
            await async_setup_buttons(hass, entry, added_buttons.extend)
            assert len(added_buttons) == 1
            btn = added_buttons[0]
            assert btn.unique_id == "entry_cal_1_calibrate"

            await btn.async_press()
            assert mgr.calibration_count == 1
            assert mgr.last_calibration_reason == "manual"
            assert btn.extra_state_attributes["last_status"] == "calibrated"
            assert btn.extra_state_attributes["last_calibration_ts"] is not None

            # One person still home -> no auto-recalibration.
            triggered_partial = await hub.async_handle_person_state_change(
                "person.alice",
                "not_home",
                all_person_states={"person.alice": "not_home", "person.bob": "home"},
                now=1000.0,
            )
            assert triggered_partial is False
            assert mgr.calibration_count == 1

            # All persons away -> silent auto-recalibration triggers.
            triggered_all = await hub.async_handle_person_state_change(
                "person.bob",
                "not_home",
                now=1000.0,
            )
            assert triggered_all is True
            assert mgr.calibration_count == 2
            assert mgr.last_calibration_reason == "all_persons_away"

            # Cooldown debounce blocks immediate re-trigger.
            triggered_debounced = await hub.async_handle_person_state_change(
                "person.alice",
                "not_home",
                now=1200.0,
            )
            assert triggered_debounced is False
            assert mgr.calibration_count == 2

            # After cooldown expires, another away event triggers again.
            triggered_after = await hub.async_handle_person_state_change(
                "person.bob",
                "not_home",
                now=5000.0,
            )
            assert triggered_after is True
            assert mgr.calibration_count == 3

            # Listener registration and cleanup via attach_person_away_listener.
            unsub = hub.attach_person_away_listener()
            assert len(hass.bus.listeners.get("state_changed", [])) == 1
            await hub.async_stop()
            assert hass.bus.listeners.get("state_changed", []) == []
            unsub()
        finally:
            await server.stop()

    asyncio.run(_run())


def test_procrustes_stabilization_prevents_rotation_or_flip() -> None:
    reference = {
        "a": (0.0, 0.0),
        "b": (4.0, 0.0),
        "c": (4.0, 3.0),
        "d": (0.0, 3.0),
    }
    # Rotate by 90 degrees and reflect across X-axis, then translate.
    transformed = {
        nid: (-y + 10.0, -x + 7.0) for nid, (x, y) in reference.items()
    }
    aligned = align_positions_procrustes(transformed, reference)
    for nid, (rx, ry) in reference.items():
        ax, ay = aligned[nid]
        assert ax == pytest.approx(rx, abs=1e-6)
        assert ay == pytest.approx(ry, abs=1e-6)

    # Integration through solve_node_positions, build_spatial_map, and compute_map_snapshot.
    ftm = {
        ("a", "b"): 4.0,
        ("b", "c"): 3.0,
        ("c", "d"): 4.0,
        ("a", "d"): 3.0,
        ("a", "c"): 5.0,
        ("b", "d"): 5.0,
    }
    solved = solve_node_positions(ftm_distances=ftm, previous_positions=reference)
    for nid, (rx, ry) in reference.items():
        assert solved[nid][0] == pytest.approx(rx, abs=1e-2)
        assert solved[nid][1] == pytest.approx(ry, abs=1e-2)

    spatial_map = build_spatial_map(ftm_distances=ftm, previous_positions=reference)
    nodes_by_id = {n["id"]: (n["x"], n["y"]) for n in spatial_map.nodes}
    for nid, (rx, ry) in reference.items():
        assert math.hypot(nodes_by_id[nid][0] - rx, nodes_by_id[nid][1] - ry) < 0.02

    snap = compute_map_snapshot(ftm_distances=ftm, previous_positions=reference)
    snap_nodes = {n["id"]: (n["x"], n["y"]) for n in snap["nodes"]}
    for nid, (rx, ry) in reference.items():
        assert math.hypot(snap_nodes[nid][0] - rx, snap_nodes[nid][1] - ry) < 0.02


def test_docker_network_audit_bind_0000_and_port_8765_exposed() -> None:
    # 1. EchoMapEngineServer defaults to 0.0.0.0 so HAOS host/core can reach container.
    default_server = EchoMapEngineServer()
    assert default_server.host == "0.0.0.0"

    # 2. engine.py explicitly binds 0.0.0.0.
    engine_src = (_ENGINE_DIR / "engine.py").read_text(encoding="utf-8")
    assert 'host="0.0.0.0"' in engine_src

    # 3. echomap_engine/config.yaml exposes 8765/tcp: 8765 under ports.
    config_text = (_ENGINE_DIR / "config.yaml").read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        assert re.search(r"(?m)^ports:\s*$", config_text) is not None
        assert re.search(r"(?m)^\s+8765/tcp:\s*8765\s*$", config_text) is not None
    else:
        parsed = yaml.safe_load(config_text)
        assert isinstance(parsed, dict)
        assert parsed.get("ports", {}).get("8765/tcp") == 8765


def test_release_readme_manifest_translations_and_bundle_parity() -> None:
    readme_path = _REPO_ROOT / "README.md"
    assert readme_path.is_file()
    readme_text = readme_path.read_text(encoding="utf-8")
    for expected in (
        "demo_mode",
        "custom:echomap-card",
        "csi_ftm_node",
        "http://127.0.0.1:8765",
        "POST",
        "/calibrate",
    ):
        assert expected in readme_text

    manifest = json.loads((_CC_DIR / "manifest.json").read_text(encoding="utf-8"))
    keys = list(manifest.keys())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])

    strings = json.loads((_CC_DIR / "strings.json").read_text(encoding="utf-8"))
    fr = json.loads((_CC_DIR / "translations" / "fr.json").read_text(encoding="utf-8"))
    assert "entity" in strings and "button" in strings["entity"]
    assert strings["entity"]["button"]["calibrate"]["name"]
    assert fr["entity"]["button"]["calibrate"]["name"]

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
