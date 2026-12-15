"""Unit tests for Add-on UI options, live ingestion pipeline, hub push, and branding."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import struct
import types
from typing import Any
from urllib import error as urllib_error, request as urllib_request

import pytest

from custom_components.echomap import async_setup_entry, async_unload_entry
from custom_components.echomap.const import (
    CONF_CSI_SENSORS,
    CONF_DETERMINISTIC_ENTITIES,
    CONF_ENGINE_URL,
)
from custom_components.echomap.hub import EchoMapHub
from custom_components.echomap.zigbee_topology import (
    TopologySnapshot,
    ZigbeeLink,
    ZigbeeNode,
)
from echomap_engine.engine import LiveIngestionPipeline, load_options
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


def _parse_simple_yaml_block(text: str, section: str) -> dict[str, str]:
    """Minimal fallback parser for flat key: value YAML sections when PyYAML is absent."""
    result: dict[str, str] = {}
    in_section = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            in_section = line.strip() == f"{section}:"
            continue
        if in_section and ":" in line:
            k, v = line.strip().split(":", 1)
            result[k.strip()] = v.strip().strip('"').strip("'")
    return result


def test_addon_config_options_translations_and_numpy_pin(tmp_path: Path) -> None:
    config_text = (_ENGINE_DIR / "config.yaml").read_text(encoding="utf-8")
    en_text = (_ENGINE_DIR / "translations" / "en.yaml").read_text(encoding="utf-8")
    fr_text = (_ENGINE_DIR / "translations" / "fr.yaml").read_text(encoding="utf-8")

    expected_options = {
        "mode",
        "port",
        "zigbee_source",
        "z2m_base_topic",
        "lqi_poll_interval_seconds",
        "update_hz",
        "particle_count",
        "log_level",
    }

    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        opts = _parse_simple_yaml_block(config_text, "options")
        schemas = _parse_simple_yaml_block(config_text, "schema")
        assert set(opts.keys()) == expected_options
        assert set(schemas.keys()) == expected_options
        assert opts["mode"] == "demo"
        assert schemas["mode"] == "list(demo|live)"
        assert schemas["zigbee_source"] == "list(auto|zha|zigbee2mqtt|none)"
        assert schemas["update_hz"] == "float(0.5,10.0)"
        assert schemas["particle_count"] == "int(50,1000)"
        assert re.search(r'(?m)^version:\s*"0\.1\.(?:[2-9]|\d{2,})"', config_text)
        for key in expected_options:
            assert re.search(rf"(?m)^\s+{key}:\s*$", en_text)
            assert re.search(rf"(?m)^\s+{key}:\s*$", fr_text)
    else:
        cfg = yaml.safe_load(config_text)
        assert cfg["version"] >= "0.1.2"
        assert set(cfg["options"].keys()) == expected_options
        assert set(cfg["schema"].keys()) == expected_options
        assert cfg["options"]["mode"] == "demo"
        assert cfg["schema"]["mode"] == "list(demo|live)"
        assert cfg["schema"]["zigbee_source"] == "list(auto|zha|zigbee2mqtt|none)"
        assert cfg["schema"]["update_hz"] == "float(0.5,10.0)"
        assert cfg["schema"]["particle_count"] == "int(50,1000)"
        en_yaml = yaml.safe_load(en_text)
        fr_yaml = yaml.safe_load(fr_text)
        for key in expected_options:
            assert en_yaml["configuration"][key]["name"]
            assert en_yaml["configuration"][key]["description"]
            assert fr_yaml["configuration"][key]["name"]
            assert fr_yaml["configuration"][key]["description"]

    # Backward compatibility with legacy demo_mode option.
    legacy_opts_path = tmp_path / "legacy_options.json"
    legacy_opts_path.write_text(json.dumps({"demo_mode": False}), encoding="utf-8")
    loaded_legacy = load_options(legacy_opts_path)
    assert loaded_legacy["mode"] == "live"
    assert loaded_legacy["demo_mode"] is False

    # Modern mode + CPU clamping.
    modern_opts_path = tmp_path / "modern_options.json"
    modern_opts_path.write_text(
        json.dumps(
            {
                "mode": "live",
                "update_hz": 5.0,
                "particle_count": 300,
                "zigbee_source": "zigbee2mqtt",
                "z2m_base_topic": "z2m_custom",
                "log_level": "debug",
            }
        ),
        encoding="utf-8",
    )
    loaded_modern = load_options(modern_opts_path)
    assert loaded_modern["mode"] == "live"
    assert loaded_modern["demo_mode"] is False
    assert loaded_modern["update_hz"] == 5.0
    assert loaded_modern["particle_count"] == 300
    assert loaded_modern["zigbee_source"] == "zigbee2mqtt"
    assert loaded_modern["z2m_base_topic"] == "z2m_custom"
    assert loaded_modern["log_level"] == "debug"

    # NumPy < 2.0 pin and import check in Dockerfile & CI workflow.
    dockerfile_text = (_ENGINE_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "numpy>=1.26.4,<2.0" in dockerfile_text
    assert "import numpy as np" in dockerfile_text
    ci_text = (_REPO_ROOT / ".github" / "workflows" / "validate.yml").read_text(
        encoding="utf-8"
    )
    assert "numpy>=1.26.4,<2.0" in ci_text


def test_live_mode_post_ingest_feeds_get_snapshot(tmp_path: Path) -> None:
    async def _run() -> None:
        pipeline = LiveIngestionPipeline(particle_count=120, seed=7)
        server_box: dict[str, EchoMapEngineServer] = {}

        def _on_ingest(payload: dict[str, Any]) -> dict[str, Any]:
            snap = pipeline.ingest(payload)
            server_box["srv"].update_snapshot(snap)
            return {
                "status": "ingested",
                "mode": "live",
                "target_count": len(snap.get("targets", [])),
            }

        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_ingest=_on_ingest,
        )
        server_box["srv"] = server
        await server.start()
        base_url = f"http://127.0.0.1:{server.bound_port}"
        try:
            st_get, body_get = await asyncio.to_thread(
                _http_json, f"{base_url}/ingest", method="GET"
            )
            assert st_get == 405
            assert body_get["error"] == "method_not_allowed"

            st_bad, body_bad = await asyncio.to_thread(
                _http_json,
                f"{base_url}/ingest",
                method="POST",
                raw_body=b"{invalid",
            )
            assert st_bad == 400
            assert body_bad["error"] == "invalid_json"

            payload = {
                "ftm_distances": {
                    "n1|n2": 4.0,
                    "n2|n3": 3.0,
                    "n3|n4": 4.0,
                    "n1|n4": 3.0,
                    "n1|n3": 5.0,
                    "n2|n4": 5.0,
                },
                "lqi_matrix": {"n1|n2": 220, "n2|n3": 140},
                "rooms": [
                    {
                        "area_id": "salon",
                        "name": "Salon",
                        "polygon": [[0.0, 0.0], [4.0, 0.0], [4.0, 3.0], [0.0, 3.0], [0.0, 0.0]],
                    }
                ],
                "csi_samples": {"n1|n2": 0.6},
                "door_events": [{"door_id": "binary_sensor.door_salon", "is_open": True}],
                "plug_states": [{"entity_id": "sensor.tv_plug", "area_id": "salon", "power_w": 65.0}],
                "timestamp": 1000.0,
            }
            st_ok, body_ok = await asyncio.to_thread(
                _http_json, f"{base_url}/ingest", method="POST", payload=payload
            )
            assert st_ok == 200
            assert body_ok["status"] == "ingested"
            assert body_ok["target_count"] >= 1

            st_snap, snap = await asyncio.to_thread(_http_json, f"{base_url}/snapshot")
            assert st_snap == 200
            assert snap["bounds"]["width_m"] > 0.0
            assert len(snap["nodes"]) == 4
            assert len(snap["rooms"]) == 1
            assert len(snap["targets"]) >= 1
        finally:
            await server.stop()

    asyncio.run(_run())


def test_hub_async_push_ingest_and_network_tolerance(tmp_path: Path) -> None:
    async def _run() -> None:
        received: list[dict[str, Any]] = []
        server = EchoMapEngineServer(
            host="127.0.0.1",
            port=0,
            layout_path=tmp_path / "layout.json",
            on_ingest=lambda payload: received.append(dict(payload)) or {"status": "ingested"},
        )
        await server.start()
        hass = types.SimpleNamespace(
            data={},
            config=types.SimpleNamespace(path=lambda *parts: ""),
        )
        hub = EchoMapHub(
            hass,
            engine_url=f"http://127.0.0.1:{server.bound_port}",
            layout_storage_path=tmp_path / "ha_layout.json",
        )
        try:
            res = await hub.async_push_ingest({"csi_samples": {"n1|n2": 0.42}})
            assert res is not None
            assert res["status"] == "ingested"
            assert received == [{"csi_samples": {"n1|n2": 0.42}}]

            # Topology push helper forwards LQI matrix.
            class _FakeCollector:
                async def async_collect(self, *, force: bool = False) -> TopologySnapshot:
                    return TopologySnapshot(
                        nodes={
                            "a": ZigbeeNode("a", "Router A", "Router"),
                            "b": ZigbeeNode("b", "Router B", "Router"),
                        },
                        links=[ZigbeeLink("a", "b", 198)],
                        source="zha",
                    )

            topo_res = await hub.async_push_topology(_FakeCollector())
            assert topo_res is not None
            assert received[-1] == {"lqi_matrix": {"a|b": 198.0}}
        finally:
            await server.stop()

        # When engine is stopped/restarting, async_push_ingest returns None without raising.
        offline_res = await hub.async_push_ingest({"csi_samples": {"n1|n2": 0.9}})
        assert offline_res is None

    asyncio.run(_run())


def test_ha_integration_wires_csi_and_deterministic_ingest(tmp_path: Path) -> None:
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
            class _FakeEntriesMgr:
                async def async_forward_entry_setups(self, entry: Any, platforms: Any) -> None:
                    return None

                async def async_unload_platforms(self, entry: Any, platforms: Any) -> bool:
                    return True

            hass = types.SimpleNamespace(
                data={},
                http=types.SimpleNamespace(async_register_static_paths=lambda c: asyncio.sleep(0)),
                bus=types.SimpleNamespace(async_listen=lambda *a: (lambda: None), async_listen_once=lambda *a: (lambda: None)),
                config_entries=_FakeEntriesMgr(),
                config=types.SimpleNamespace(path=lambda *parts: str(tmp_path / parts[-1])),
            )
            entry = types.SimpleNamespace(
                entry_id="live_entry_1",
                data={CONF_ENGINE_URL: f"http://127.0.0.1:{server.bound_port}"},
                options={
                    CONF_DETERMINISTIC_ENTITIES: ["binary_sensor.door_salon"],
                    CONF_CSI_SENSORS: ["sensor.salon_csi_variance"],
                },
            )
            assert await async_setup_entry(hass, entry) is True
            listeners = hass.data.get("_tracked_state_listeners", [])
            assert len(listeners) == 2

            # Trigger both callbacks and yield to let background tasks finish.
            for entity_ids, cb in listeners:
                if "binary_sensor.door_salon" in entity_ids:
                    cb(
                        types.SimpleNamespace(
                            data={
                                "entity_id": "binary_sensor.door_salon",
                                "new_state": types.SimpleNamespace(state="on", attributes={}),
                            }
                        )
                    )
                if "sensor.salon_csi_variance" in entity_ids:
                    cb(
                        types.SimpleNamespace(
                            data={
                                "entity_id": "sensor.salon_csi_variance",
                                "new_state": types.SimpleNamespace(state="0.75", attributes={}),
                            }
                        )
                    )

            await asyncio.sleep(0.25)
            assert any("door_events" in item for item in pushed)
            assert any("csi_samples" in item for item in pushed)
            assert await async_unload_entry(hass, entry) is True
        finally:
            await server.stop()

    asyncio.run(_run())


def test_generated_branding_pngs_valid_and_synced() -> None:
    expected_assets = [
        (_ENGINE_DIR / "icon.png", (256, 256)),
        (_ENGINE_DIR / "logo.png", (250, 100)),
        (_CC_DIR / "brand" / "icon.png", (256, 256)),
        (_CC_DIR / "brand" / "logo.png", (256, 256)),
        (_BUNDLED_DIR / "brand" / "icon.png", (256, 256)),
        (_BUNDLED_DIR / "brand" / "logo.png", (256, 256)),
        (_REPO_ROOT / "assets" / "echomap_banner.png", (1200, 360)),
    ]
    for path, expected_dims in expected_assets:
        assert path.is_file(), f"Missing branding asset: {path}"
        raw = path.read_bytes()
        assert len(raw) > 1024, f"Branding PNG too small: {path} ({len(raw)} bytes)"
        assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG header: {path}"
        assert raw[12:16] == b"IHDR", f"Missing IHDR chunk: {path}"
        dims = struct.unpack(">II", raw[16:24])
        assert dims == expected_dims, f"Unexpected dimensions for {path}: {dims}"

    readme_text = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "assets/echomap_banner.png" in readme_text
