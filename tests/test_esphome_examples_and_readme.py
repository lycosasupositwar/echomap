"""Unit tests for ESPHome examples, official repository URLs, and README documentation."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EXAMPLES_DIR = _REPO_ROOT / "esphome" / "examples"
_README_PATH = _REPO_ROOT / "README.md"
_REPO_YAML_PATH = _REPO_ROOT / "repository.yaml"
_CONFIG_YAML_PATH = _REPO_ROOT / "echomap_engine" / "config.yaml"
_MANIFEST_PATH = _REPO_ROOT / "custom_components" / "echomap" / "manifest.json"
_BUNDLED_MANIFEST_PATH = (
    _REPO_ROOT / "echomap_engine" / "bundled_integration" / "echomap" / "manifest.json"
)

_EXPECTED_REPO_URL = "https://github.com/lycosasupositwar/echomap"
_EXPECTED_ESPHOME_SOURCE = "github://lycosasupositwar/echomap@main"


def _load_esphome_yaml(path: Path) -> dict[str, Any] | None:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return None

    class _EspHomeLoader(yaml.SafeLoader):
        pass

    def _secret_constructor(loader: yaml.Loader, node: yaml.Node) -> str:
        return f"!secret:{loader.construct_scalar(node)}"

    _EspHomeLoader.add_constructor("!secret", _secret_constructor)
    loaded = yaml.load(text, Loader=_EspHomeLoader)
    assert isinstance(loaded, dict), f"{path.name} did not parse to a YAML mapping"
    return loaded


def test_esphome_examples_exist_and_match_csi_ftm_node_schema() -> None:
    expected_boards = {
        "echomap-esp32-s3.yaml": ("esp32-s3-devkitc-1", "esp32s3"),
        "echomap-esp32-c6.yaml": ("esp32-c6-devkitc-1", "esp32c6"),
        "echomap-esp32-s2-mini.yaml": ("lolin_s2_mini", "esp32s2"),
    }

    secrets_path = _EXAMPLES_DIR / "secrets.yaml.example"
    assert secrets_path.is_file()
    secrets_text = secrets_path.read_text(encoding="utf-8")
    for secret_key in (
        "wifi_ssid",
        "wifi_password",
        "api_encryption_key",
        "ota_password",
    ):
        assert f"{secret_key}:" in secrets_text
    parsed_secrets = _load_esphome_yaml(secrets_path)
    if parsed_secrets is not None:
        for secret_key in (
            "wifi_ssid",
            "wifi_password",
            "api_encryption_key",
            "ota_password",
        ):
            assert secret_key in parsed_secrets

    # ESP32-H2 has no Wi-Fi radio and must NOT have a csi_ftm_node example YAML.
    assert not any("h2" in p.name.lower() for p in _EXAMPLES_DIR.glob("*.yaml"))

    for filename, (expected_board, expected_variant) in expected_boards.items():
        yaml_path = _EXAMPLES_DIR / filename
        assert yaml_path.is_file(), f"Missing ESPHome example: {yaml_path}"
        text = yaml_path.read_text(encoding="utf-8")

        for required_token in (
            "substitutions:",
            "node_name:",
            "friendly_name:",
            "room_name:",
            "esp-idf",
            "power_save_mode: none",
            _EXPECTED_ESPHOME_SOURCE,
            "path: esphome/components",
            "components: [csi_ftm_node]",
            "CONFIG_ESP_WIFI_CSI_ENABLED",
            "CONFIG_ESP_WIFI_FTM_ENABLE",
            "csi_ftm_node:",
            expected_board,
            expected_variant,
        ):
            assert required_token in text, f"{required_token!r} missing in {filename}"

        parsed = _load_esphome_yaml(yaml_path)
        if parsed is not None:
            assert parsed["esp32"]["board"] == expected_board
            assert parsed["esp32"]["variant"] == expected_variant
            assert parsed["esp32"]["framework"]["type"] == "esp-idf"
            assert parsed["wifi"]["power_save_mode"] == "none"
            assert parsed["external_components"][0]["source"] == _EXPECTED_ESPHOME_SOURCE
            assert parsed["external_components"][0]["path"] == "esphome/components"
            assert parsed["external_components"][0]["components"] == ["csi_ftm_node"]
            node_cfg = parsed["csi_ftm_node"]
            assert node_cfg["sample_window_size"] == 128
            assert node_cfg["ftm_enabled"] is True


def test_official_github_urls_and_readme_links() -> None:
    for path in (_README_PATH, _REPO_YAML_PATH, _CONFIG_YAML_PATH, _MANIFEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert "github.com/echomap/echomap" not in text, (
            f"Old placeholder GitHub URL remains in {path}"
        )
        assert _EXPECTED_REPO_URL in text, f"Official repo URL missing in {path}"

    manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["documentation"] == _EXPECTED_REPO_URL
    assert manifest["issue_tracker"] == f"{_EXPECTED_REPO_URL}/issues"
    assert _BUNDLED_MANIFEST_PATH.read_bytes() == _MANIFEST_PATH.read_bytes()

    readme_text = _README_PATH.read_text(encoding="utf-8")
    for required in (
        _EXPECTED_REPO_URL,
        "ESP32-S3",
        "ESP32-C6",
        "ESP32-S2",
        "ESP32-H2",
        "esphome/examples/echomap-esp32-s3.yaml",
        "esphome/examples/echomap-esp32-c6.yaml",
        "esphome/examples/echomap-esp32-s2-mini.yaml",
        "esphome/examples/secrets.yaml.example",
        "echomap/save_layout",
        "detected_by",
        "primary_sensor",
        "2D / 3D",
    ):
        assert required in readme_text, f"{required!r} missing in README.md"

    # Verify every local markdown link in README.md resolves to an existing file.
    for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", readme_text):
        target = match.group(1).strip()
        if target.startswith(("http://", "https://", "#")):
            continue
        resolved = (_REPO_ROOT / target).resolve()
        assert resolved.exists(), f"Broken local link in README.md: {target}"
