"""EchoMap Engine entrypoint (Phase 1 + Phase 2 + Phase 3 tracking)."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    from .map_solver import RadioPropagationModel, build_spatial_map
    from .particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from .walkthrough import WalkthroughSession
except ImportError:
    from map_solver import RadioPropagationModel, build_spatial_map
    from particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from walkthrough import WalkthroughSession

OPTIONS_PATH = Path("/data/options.json")
DEFAULT_OPTIONS: dict[str, Any] = {
    "log_level": "info",
    "lqi_poll_interval_seconds": 900,
}

_LOGGER = logging.getLogger("echomap_engine")


def load_options(options_path: Path = OPTIONS_PATH) -> dict[str, Any]:
    """Load add-on options from /data/options.json with safe defaults."""
    options = dict(DEFAULT_OPTIONS)
    if not options_path.exists():
        return options
    try:
        raw = json.loads(options_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            options.update(raw)
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.warning("Unable to read %s (%s); using defaults.", options_path, err)
    return options


def configure_logging(level_name: str) -> None:
    """Configure root logger level from add-on options."""
    level = getattr(logging, str(level_name).upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def compute_map_snapshot(
    ftm_distances: Mapping[tuple[str, str], float] | None = None,
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    model: RadioPropagationModel | None = None,
    walkthrough: WalkthroughSession | None = None,
) -> dict[str, Any]:
    """Compute a 2D spatial map dictionary from FTM distances, LQI, and rooms."""
    snapshot = build_spatial_map(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        model=model,
    ).to_dict()
    if walkthrough is not None:
        snapshot["rooms"] = walkthrough.to_room_dicts()
    return snapshot


def step_tracking(
    tracker: ParticleTracker | None = None,
    *,
    map_snapshot: Mapping[str, Any] | None = None,
    bounds: Mapping[str, Any] | None = None,
    rooms: Sequence[Mapping[str, Any]] | None = None,
    inferred_walls: Sequence[Any] | None = None,
    node_positions: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    radio_links: Sequence[Any] | None = None,
    csi_links: Mapping[tuple[str, str], float] | None = None,
    zigbee_links: Mapping[tuple[str, str], float] | None = None,
    radio_observations: Mapping[str, Any] | None = None,
    door_events: Sequence[Any] | None = None,
    power_plugs: Sequence[Any] | None = None,
    breathing_by_area: Mapping[str, float] | None = None,
    timestamp: float | None = None,
) -> dict[str, Any]:
    """Run one particle-filter tracking step and return the full map snapshot."""
    active_tracker = tracker if tracker is not None else ParticleTracker()
    snapshot_map = map_snapshot or {}

    raw_bounds = bounds if bounds is not None else snapshot_map.get("bounds") or {}
    normalized_bounds = {
        "width_m": round(float(raw_bounds.get("width_m", 0.0) or 0.0), 3),
        "height_m": round(float(raw_bounds.get("height_m", 0.0) or 0.0), 3),
    }

    raw_rooms = rooms if rooms is not None else snapshot_map.get("rooms") or []
    normalized_rooms = [dict(room) for room in raw_rooms]

    raw_walls = (
        inferred_walls
        if inferred_walls is not None
        else snapshot_map.get("inferred_walls") or []
    )
    normalized_walls = [
        wall.to_dict() if hasattr(wall, "to_dict") else dict(wall)
        for wall in raw_walls
    ]

    resolved_nodes = (
        node_positions
        if node_positions is not None
        else snapshot_map.get("nodes")
    )
    resolved_ts = float(time.time() if timestamp is None else timestamp)

    targets = active_tracker.step(
        bounds=normalized_bounds,
        rooms=normalized_rooms,
        inferred_walls=normalized_walls,
        node_positions=resolved_nodes,
        radio_links=radio_links,
        csi_links=csi_links,
        zigbee_links=zigbee_links,
        radio_observations=radio_observations,
        door_events=door_events,
        power_plugs=power_plugs,
        breathing_by_area=breathing_by_area,
        timestamp=resolved_ts,
    )

    return {
        "timestamp": resolved_ts,
        "bounds": normalized_bounds,
        "rooms": normalized_rooms,
        "inferred_walls": normalized_walls,
        "targets": targets,
    }


async def run_engine() -> None:
    """Run the Phase 1 engine lifecycle until shutdown signal."""
    options = load_options()
    configure_logging(str(options.get("log_level", "info")))
    poll_interval = int(options.get("lqi_poll_interval_seconds", 900))
    _LOGGER.info(
        "EchoMap Engine (Phase 1) started with lqi_poll_interval_seconds=%s.",
        poll_interval,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            # Windows event loops do not support add_signal_handler.
            pass

    await stop_event.wait()
    _LOGGER.info("EchoMap Engine stopped cleanly.")


def main() -> None:
    """CLI entrypoint."""
    try:
        asyncio.run(run_engine())
    except KeyboardInterrupt:
        _LOGGER.info("EchoMap Engine interrupted.")


if __name__ == "__main__":
    main()
