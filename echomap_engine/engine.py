"""EchoMap Engine entrypoint (Phase 1–4 server, demo simulator & tracking)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import signal
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    from .calibration import CalibrationManager
    from .map_solver import RadioPropagationModel, build_spatial_map
    from .particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from .server import DEFAULT_LAYOUT_OVERRIDES_PATH, EchoMapEngineServer
    from .walkthrough import WalkthroughSession
except ImportError:
    from calibration import CalibrationManager
    from map_solver import RadioPropagationModel, build_spatial_map
    from particle_tracker import DoorEvent, ParticleTracker, PlugState, RadioLink
    from server import DEFAULT_LAYOUT_OVERRIDES_PATH, EchoMapEngineServer
    from walkthrough import WalkthroughSession

OPTIONS_PATH = Path("/data/options.json")
DEFAULT_OPTIONS: dict[str, Any] = {
    "log_level": "info",
    "lqi_poll_interval_seconds": 900,
    "demo_mode": True,
    "port": 8765,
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
    previous_positions: Mapping[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Compute a 2D spatial map dictionary from FTM distances, LQI, and rooms."""
    snapshot = build_spatial_map(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        model=model,
        previous_positions=previous_positions,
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


class DemoScenarioSimulator:
    """Simulated 2-room, 1-wall, 1-2 target scenario for out-of-the-box demo mode."""

    def __init__(
        self,
        *,
        num_targets: int = 2,
        tick_hz: float = 4.0,
        seed: int = 42,
    ) -> None:
        self.num_targets = max(1, min(2, int(num_targets)))
        self.tick_hz = max(2.0, min(5.0, float(tick_hz)))
        self._bounds = {"width_m": 11.5, "height_m": 4.8}
        self._rooms: list[dict[str, Any]] = [
            {
                "area_id": "salon",
                "name": "Salon",
                "polygon": [[0.0, 0.0], [6.2, 0.0], [6.2, 4.8], [0.0, 4.8], [0.0, 0.0]],
            },
            {
                "area_id": "cuisine",
                "name": "Cuisine",
                "polygon": [[6.2, 0.0], [11.5, 0.0], [11.5, 4.8], [6.2, 4.8], [6.2, 0.0]],
            },
        ]
        self._walls: list[dict[str, Any]] = [
            {
                "id": "wall_salon_cuisine",
                "from": [6.2, 0.0],
                "to": [6.2, 3.1],
                "attenuation_db": 18.5,
                "type": "load_bearing",
                "area_ids": ["salon", "cuisine"],
            }
        ]
        self._nodes: dict[str, tuple[float, float]] = {
            "esp_salon_1": (0.8, 0.8),
            "esp_salon_2": (5.4, 4.0),
            "esp_cuisine_1": (6.9, 0.8),
            "esp_cuisine_2": (10.7, 4.0),
        }
        self._tracker = ParticleTracker(
            num_particles=180,
            csi_only_spawn_confirm_steps=1,
            seed=seed,
        )
        self._step_idx = 0

    def next_snapshot(self, timestamp: float | None = None) -> dict[str, Any]:
        """Advance the demo simulation by one tick and return the tracking snapshot."""
        dt = 1.0 / self.tick_hz
        ts = float(time.time() if timestamp is None else timestamp)
        phase = self._step_idx * dt * 0.75
        self._step_idx += 1

        x1 = 3.1 + 1.6 * math.sin(phase)
        y1 = 2.4 + 1.1 * math.cos(phase * 0.8)
        links: list[RadioLink] = [
            RadioLink(
                link_id="demo_salon",
                start=(max(0.4, x1 - 0.6), max(0.4, y1 - 0.8)),
                end=(min(5.8, x1 + 0.6), min(4.4, y1 + 0.8)),
                intensity=2.4,
                kind="csi",
            )
        ]

        if self.num_targets >= 2:
            x2 = 8.85 + 1.4 * math.cos(phase * 0.65)
            y2 = 2.4 + 1.1 * math.sin(phase * 0.9)
            links.append(
                RadioLink(
                    link_id="demo_cuisine",
                    start=(max(6.6, x2 - 0.6), max(0.4, y2 - 0.8)),
                    end=(min(11.1, x2 + 0.6), min(4.4, y2 + 0.8)),
                    intensity=2.3,
                    kind="zigbee",
                )
            )

        return step_tracking(
            self._tracker,
            bounds=self._bounds,
            rooms=self._rooms,
            inferred_walls=self._walls,
            node_positions=self._nodes,
            radio_links=links,
            timestamp=ts,
        )


async def run_engine(
    *,
    options_path: Path = OPTIONS_PATH,
    layout_path: Path = DEFAULT_LAYOUT_OVERRIDES_PATH,
) -> None:
    """Run the EchoMap engine HTTP server and optional demo tracking loop."""
    options = load_options(options_path)
    configure_logging(str(options.get("log_level", "info")))
    poll_interval = int(options.get("lqi_poll_interval_seconds", 900))
    demo_mode = bool(options.get("demo_mode", True))
    port = int(options.get("port", 8765))

    calibration_manager = CalibrationManager()
    simulator = DemoScenarioSimulator() if demo_mode else None
    server = EchoMapEngineServer(
        host="0.0.0.0",
        port=port,
        layout_path=layout_path,
        on_calibrate=lambda payload: calibration_manager.calibrate(
            reason=str(payload.get("reason", "manual"))
        ),
    )
    if simulator is not None:
        server.update_snapshot(simulator.next_snapshot())

    await server.start()
    _LOGGER.info(
        "EchoMap Engine started on port %s (demo_mode=%s, lqi_poll_interval_seconds=%s).",
        server.bound_port,
        demo_mode,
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

    try:
        if simulator is not None:
            tick_interval = 1.0 / simulator.tick_hz
            while not stop_event.is_set():
                server.update_snapshot(simulator.next_snapshot())
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=tick_interval)
                except asyncio.TimeoutError:
                    continue
        else:
            await stop_event.wait()
    finally:
        await server.stop()
        _LOGGER.info("EchoMap Engine stopped cleanly.")


def main() -> None:
    """CLI entrypoint."""
    try:
        asyncio.run(run_engine())
    except KeyboardInterrupt:
        _LOGGER.info("EchoMap Engine interrupted.")


if __name__ == "__main__":
    main()
