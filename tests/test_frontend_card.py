"""Targeted unit tests for EchoMap Phase 4 Lot 2 (Lovelace card & bundle sync)."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CARD_PATH = (
    _REPO_ROOT / "custom_components" / "echomap" / "frontend" / "echomap-card.js"
)
_BUNDLED_CARD_PATH = (
    _REPO_ROOT
    / "echomap_engine"
    / "bundled_integration"
    / "echomap"
    / "frontend"
    / "echomap-card.js"
)
_WS_API_PATH = _REPO_ROOT / "custom_components" / "echomap" / "websocket_api.py"
_CONST_PATH = _REPO_ROOT / "custom_components" / "echomap" / "const.py"


def _assert_balanced_js_delimiters(source: str) -> None:
    """Verify {}, [], () are balanced outside JS strings and comments."""
    stack: list[str] = []
    matching = {"}": "{", "]": "[", ")": "("}
    i = 0
    n = len(source)
    state = "code"
    template_brace_depth: list[int] = []

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if state == "line_comment":
            if ch == "\n":
                state = "code"
            i += 1
            continue
        if state == "block_comment":
            if ch == "*" and nxt == "/":
                state = "code"
                i += 2
            else:
                i += 1
            continue
        if state in {"single_str", "double_str"}:
            quote = "'" if state == "single_str" else '"'
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                state = "code"
            i += 1
            continue
        if state == "template_str":
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                state = "code"
                i += 1
                continue
            if ch == "$" and nxt == "{":
                stack.append("{")
                template_brace_depth.append(len(stack))
                state = "code"
                i += 2
                continue
            i += 1
            continue

        # state == "code"
        if ch == "/" and nxt == "/":
            state = "line_comment"
            i += 2
            continue
        if ch == "/" and nxt == "*":
            state = "block_comment"
            i += 2
            continue
        if ch == "'":
            state = "single_str"
            i += 1
            continue
        if ch == '"':
            state = "double_str"
            i += 1
            continue
        if ch == "`":
            state = "template_str"
            i += 1
            continue
        if ch in "{[(":
            stack.append(ch)
        elif ch in "}])":
            assert stack and stack[-1] == matching[ch], f"Unmatched {ch} at index {i}"
            if ch == "}" and template_brace_depth and len(stack) == template_brace_depth[-1]:
                template_brace_depth.pop()
                stack.pop()
                state = "template_str"
                i += 1
                continue
            stack.pop()
        i += 1

    assert state == "code", f"Unterminated JS state: {state}"
    assert not stack, f"Unclosed JS delimiters: {stack}"


def test_lovelace_card_registration_methods_and_theme_vars() -> None:
    assert _CARD_PATH.is_file()
    js_src = _CARD_PATH.read_text(encoding="utf-8")
    assert len(js_src) > 1000
    _assert_balanced_js_delimiters(js_src)

    # Custom element & Lovelace card picker registration.
    assert 'customElements.define("echomap-card", EchoMapCard)' in js_src
    assert "window.customCards" in js_src
    for required_symbol in (
        "setConfig(",
        "getStubConfig(",
        "getCardSize(",
        "disconnectedCallback(",
        "ha-card",
    ):
        assert required_symbol in js_src

    # Native Home Assistant theme CSS variables.
    for css_var in (
        "--card-background-color",
        "--primary-text-color",
        "--primary-color",
        "--divider-color",
    ):
        assert css_var in js_src

    # SVG rendering & edit-mode primitives.
    for feature in (
        "viewBox",
        "load_bearing",
        "partition",
        "accuracy_m",
        "moving",
        "static",
        "trail",
        "getScreenCTM",
        "subscribeMessage",
        "callWS",
    ):
        assert feature in js_src


def test_lovelace_card_websocket_commands_match_backend() -> None:
    js_src = _CARD_PATH.read_text(encoding="utf-8")
    const_src = _CONST_PATH.read_text(encoding="utf-8")
    ws_src = _WS_API_PATH.read_text(encoding="utf-8")

    sub_match = re.search(r'WS_TYPE_SUBSCRIBE_MAP\s*=\s*"([^"]+)"', const_src)
    save_match = re.search(r'WS_TYPE_SAVE_LAYOUT\s*=\s*"([^"]+)"', const_src)
    assert sub_match and save_match

    sub_cmd = sub_match.group(1)
    save_cmd = save_match.group(1)
    assert sub_cmd == "echomap/subscribe_map"
    assert save_cmd == "echomap/save_layout"
    assert sub_cmd in js_src
    assert save_cmd in js_src

    # Verify editable payload keys match websocket_api.py schema.
    for payload_key in ("inferred_walls", "nodes"):
        assert payload_key in ws_src
        assert payload_key in js_src


def test_lovelace_card_js_syntax_with_node_if_available() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("Node.js not installed in local environment")
    proc = subprocess.run(
        [node_bin, "--check", str(_CARD_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_lovelace_card_bundled_integration_parity() -> None:
    assert _BUNDLED_CARD_PATH.is_file()
    assert _BUNDLED_CARD_PATH.read_bytes() == _CARD_PATH.read_bytes()
