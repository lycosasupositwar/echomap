"""Mobile Walk-through calibration session for EchoMap (Phase 2 Lot 2)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any, Mapping

import numpy as np


def _sanitize_signal_map(values: Mapping[str, float] | None) -> dict[str, float]:
    """Extract finite float signal measurements keyed by node/link ID."""
    if not values:
        return {}
    cleaned: dict[str, float] = {}
    for key, raw_val in values.items():
        name = str(key).strip()
        if not name:
            continue
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val):
            cleaned[name] = val
    return cleaned


def _cross_2d(
    o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _polygon_area(points: list[tuple[float, float]]) -> float:
    """Compute unsigned area of a polygon via the shoelace formula."""
    if len(points) < 3:
        return 0.0
    total = 0.0
    for idx in range(len(points)):
        x1, y1 = points[idx]
        x2, y2 = points[(idx + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def _build_closed_polygon(
    points: list[tuple[float, float]],
    *,
    padding_m: float,
) -> list[tuple[float, float]]:
    """Build a closed 2D polygon (convex hull or padded bounding box)."""
    unique_pts = sorted({(round(x, 6), round(y, 6)) for x, y in points})
    if len(unique_pts) >= 3:
        lower: list[tuple[float, float]] = []
        for p in unique_pts:
            while len(lower) >= 2 and _cross_2d(lower[-2], lower[-1], p) <= 1e-9:
                lower.pop()
            lower.append(p)

        upper: list[tuple[float, float]] = []
        for p in reversed(unique_pts):
            while len(upper) >= 2 and _cross_2d(upper[-2], upper[-1], p) <= 1e-9:
                upper.pop()
            upper.append(p)

        hull = lower[:-1] + upper[:-1]
        if len(hull) >= 3 and _polygon_area(hull) > 1e-6:
            return [*hull, hull[0]]

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    pad = max(0.05, float(padding_m))
    min_x, max_x = min(xs) - pad, max(xs) + pad
    min_y, max_y = min(ys) - pad, max(ys) + pad
    rect = [
        (min_x, min_y),
        (max_x, min_y),
        (max_x, max_y),
        (min_x, max_y),
    ]
    return [*rect, rect[0]]


@dataclass(frozen=True, slots=True)
class WalkthroughSample:
    """A single timestamped radio/position sample captured during a walk-through."""

    area_id: str
    name: str
    timestamp: float
    position: tuple[float, float]
    csi: dict[str, float]
    lqi: dict[str, float]


@dataclass(frozen=True, slots=True)
class RoomCalibration:
    """Calibrated room polygon and radio fingerprint centroid."""

    area_id: str
    name: str
    polygon: list[tuple[float, float]]
    radio_fingerprint: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize room calibration to the roadmap JSON format."""
        return {
            "area_id": self.area_id,
            "name": self.name,
            "polygon": [[round(x, 3), round(y, 3)] for x, y in self.polygon],
            "radio_fingerprint": dict(self.radio_fingerprint),
        }


class WalkthroughSession:
    """Collects walk-through samples and builds per-area polygons & fingerprints."""

    def __init__(
        self,
        *,
        initial_position: tuple[float, float] = (0.0, 0.0),
        default_padding_m: float = 0.5,
    ) -> None:
        self._last_position: tuple[float, float] = (
            float(initial_position[0]),
            float(initial_position[1]),
        )
        self._default_padding_m = float(default_padding_m)
        self._samples: list[WalkthroughSample] = []

    @property
    def samples(self) -> list[WalkthroughSample]:
        """Return a shallow copy of recorded samples."""
        return list(self._samples)

    def record_sample(
        self,
        area_id: str,
        name: str | None = None,
        *,
        position: tuple[float, float] | None = None,
        step_distance_m: float | None = None,
        heading_deg: float | None = None,
        csi: Mapping[str, float] | None = None,
        lqi: Mapping[str, float] | None = None,
        timestamp: float | None = None,
    ) -> WalkthroughSample:
        """Record a sample using either explicit 2D coordinates or step/heading."""
        area_key = str(area_id).strip()
        if not area_key:
            raise ValueError("area_id must be a non-empty string")
        area_name = (name or area_key).strip()

        if position is not None:
            px, py = float(position[0]), float(position[1])
            if not (math.isfinite(px) and math.isfinite(py)):
                raise ValueError("position coordinates must be finite")
            resolved_pos = (px, py)
        elif step_distance_m is not None or heading_deg is not None:
            step = float(step_distance_m or 0.0)
            heading_rad = math.radians(float(heading_deg or 0.0))
            if not (math.isfinite(step) and math.isfinite(heading_rad)):
                raise ValueError("step_distance_m and heading_deg must be finite")
            resolved_pos = (
                self._last_position[0] + step * math.cos(heading_rad),
                self._last_position[1] + step * math.sin(heading_rad),
            )
        else:
            resolved_pos = self._last_position

        self._last_position = resolved_pos
        ts = float(time.time() if timestamp is None else timestamp)
        sample = WalkthroughSample(
            area_id=area_key,
            name=area_name,
            timestamp=ts,
            position=resolved_pos,
            csi=_sanitize_signal_map(csi),
            lqi=_sanitize_signal_map(lqi),
        )
        self._samples.append(sample)
        return sample

    def build_rooms(self) -> list[RoomCalibration]:
        """Compute closed polygons and radio fingerprint centroids per area_id."""
        grouped: dict[str, list[WalkthroughSample]] = {}
        for sample in self._samples:
            grouped.setdefault(sample.area_id, []).append(sample)

        rooms: list[RoomCalibration] = []
        for area_id in sorted(grouped):
            area_samples = grouped[area_id]
            room_name = area_samples[-1].name
            polygon = _build_closed_polygon(
                [s.position for s in area_samples],
                padding_m=self._default_padding_m,
            )

            csi_buckets: dict[str, list[float]] = {}
            lqi_buckets: dict[str, list[float]] = {}
            for sample in area_samples:
                for key, val in sample.csi.items():
                    csi_buckets.setdefault(key, []).append(val)
                for key, val in sample.lqi.items():
                    lqi_buckets.setdefault(key, []).append(val)

            fingerprint: dict[str, Any] = {
                "csi": {
                    key: round(float(np.mean(np.asarray(vals, dtype=np.float64))), 4)
                    for key, vals in sorted(csi_buckets.items())
                },
                "lqi": {
                    key: round(float(np.mean(np.asarray(vals, dtype=np.float64))), 2)
                    for key, vals in sorted(lqi_buckets.items())
                },
                "sample_count": len(area_samples),
            }
            rooms.append(
                RoomCalibration(
                    area_id=area_id,
                    name=room_name,
                    polygon=polygon,
                    radio_fingerprint=fingerprint,
                )
            )
        return rooms

    def to_room_dicts(self) -> list[dict[str, Any]]:
        """Return serialized room calibration dictionaries."""
        return [room.to_dict() for room in self.build_rooms()]
