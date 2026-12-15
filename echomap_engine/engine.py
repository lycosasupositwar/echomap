"""EchoMap Engine entrypoint (Phase 1 + Phase 2 map solver & walk-through)."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from pathlib import Path
from typing import Any, Mapping

try:
    from .map_solver import RadioPropagationModel, build_spatial_map
    from .walkthrough import WalkthroughSession
except ImportError:
    from map_solver import RadioPropagationModel, build_spatial_map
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
