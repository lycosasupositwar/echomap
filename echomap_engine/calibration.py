"""Adaptive CSI/LQI baseline calibration and disturber masking for EchoMap."""

from __future__ import annotations

import math
import time
from typing import Any, Iterable, Mapping


_INACTIVE_STATES = frozenset({"", "off", "idle", "unavailable", "unknown", "standby"})


class CalibrationManager:
    """Manage CSI/LQI baselines, quiet auto-recalibration, and disturber masking."""

    def __init__(
        self,
        *,
        night_start_hour: int = 2,
        night_end_hour: int = 5,
        quiet_motion_threshold: float = 0.08,
        min_auto_interval_s: float = 3600.0,
        ema_alpha: float = 0.25,
        disturber_entities: Iterable[str] = (),
        disturber_zone_map: Mapping[str, Iterable[str] | str] | None = None,
    ) -> None:
        self.night_start_hour = int(night_start_hour) % 24
        self.night_end_hour = int(night_end_hour) % 24
        self.quiet_motion_threshold = max(0.0, float(quiet_motion_threshold))
        self.min_auto_interval_s = max(0.0, float(min_auto_interval_s))
        self.ema_alpha = min(1.0, max(0.01, float(ema_alpha)))

        self._disturber_entities: set[str] = {
            str(eid).strip().lower() for eid in disturber_entities if str(eid).strip()
        }
        self._disturber_links: dict[str, set[str]] = {}
        if disturber_zone_map:
            for eid, raw_links in disturber_zone_map.items():
                norm_eid = str(eid).strip().lower()
                if not norm_eid:
                    continue
                self._disturber_entities.add(norm_eid)
                if isinstance(raw_links, str):
                    links = {raw_links.strip()} if raw_links.strip() else set()
                else:
                    links = {str(item).strip() for item in raw_links if str(item).strip()}
                if links:
                    self._disturber_links[norm_eid] = links

        self.csi_baseline: dict[str, float] = {}
        self.lqi_baseline: dict[tuple[str, str], float] = {}
        self.last_calibration_ts: float | None = None
        self.last_calibration_reason: str | None = None
        self.calibration_count: int = 0
        self.active_disturbers: set[str] = set()

    def _is_known_disturber(self, entity_id: str) -> bool:
        norm = entity_id.strip().lower()
        return (
            norm.startswith(("fan.", "climate."))
            or norm in self._disturber_entities
            or norm in self._disturber_links
        )

    def update_disturber_state(
        self,
        entity_id: str,
        state: str,
        *,
        affected_links: Iterable[str] | None = None,
    ) -> bool:
        """Update active disturber state (e.g. fan.*, climate.*) and link mask."""
        norm_id = str(entity_id).strip().lower()
        if not norm_id or not self._is_known_disturber(norm_id):
            return False

        if affected_links is not None:
            links = {str(item).strip() for item in affected_links if str(item).strip()}
            if links:
                self._disturber_links[norm_id] = links

        norm_state = str(state or "").strip().lower()
        is_active = norm_state not in _INACTIVE_STATES
        if is_active:
            self.active_disturbers.add(norm_id)
        else:
            self.active_disturbers.discard(norm_id)
        return is_active

    def _has_global_disturber(self) -> bool:
        return any(eid not in self._disturber_links for eid in self.active_disturbers)

    def is_link_masked(self, link_id: str) -> bool:
        """Return True when an active disturber masks this link or all links."""
        if not self.active_disturbers:
            return False
        if self._has_global_disturber():
            return True
        target = str(link_id).strip()
        for eid in self.active_disturbers:
            if target in self._disturber_links.get(eid, set()):
                return True
        return False

    def _is_lqi_pair_masked(self, a: str, b: str) -> bool:
        if not self.active_disturbers:
            return False
        if self._has_global_disturber():
            return True
        candidates = (
            a,
            b,
            f"{a}->{b}",
            f"{b}->{a}",
            f"{a}-{b}",
            f"{b}-{a}",
        )
        return any(self.is_link_masked(candidate) for candidate in candidates)

    def filter_observations(
        self,
        csi_samples: Mapping[str, float] | None = None,
        lqi_samples: Mapping[tuple[str, str], float] | None = None,
    ) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
        """Temporarily exclude CSI/LQI links affected by active disturbers."""
        filtered_csi: dict[str, float] = {}
        if csi_samples:
            for link_id, raw_val in csi_samples.items():
                key = str(link_id).strip()
                if not key or self.is_link_masked(key):
                    continue
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(val):
                    filtered_csi[key] = val

        filtered_lqi: dict[tuple[str, str], float] = {}
        if lqi_samples:
            for pair, raw_val in lqi_samples.items():
                if not isinstance(pair, tuple) or len(pair) != 2:
                    continue
                a, b = str(pair[0]).strip(), str(pair[1]).strip()
                if not a or not b or a == b or self._is_lqi_pair_masked(a, b):
                    continue
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(val):
                    filtered_lqi[(a, b)] = val

        return filtered_csi, filtered_lqi

    def apply_csi_baseline(
        self, csi_samples: Mapping[str, float]
    ) -> dict[str, float]:
        """Subtract learned noise baseline and zero out masked links."""
        adjusted: dict[str, float] = {}
        for link_id, raw_val in csi_samples.items():
            key = str(link_id).strip()
            if not key:
                continue
            if self.is_link_masked(key):
                adjusted[key] = 0.0
                continue
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val):
                continue
            baseline = self.csi_baseline.get(key, 0.0)
            adjusted[key] = round(max(0.0, val - baseline), 6)
        return adjusted

    def _in_night_window(self, local_hour: int) -> bool:
        hour = int(local_hour) % 24
        if self.night_start_hour <= self.night_end_hour:
            return self.night_start_hour <= hour < self.night_end_hour
        return hour >= self.night_start_hour or hour < self.night_end_hour

    def should_auto_calibrate(
        self,
        *,
        all_persons_away: bool = False,
        local_hour: int | None = None,
        motion_level: float = 0.0,
        now: float | None = None,
    ) -> str | None:
        """Determine whether an automatic silent recalibration should run."""
        ts = float(time.time() if now is None else now)
        if self._has_global_disturber():
            return None
        if (
            self.last_calibration_ts is not None
            and (ts - self.last_calibration_ts) < self.min_auto_interval_s
        ):
            return None
        if all_persons_away:
            return "all_away"
        if (
            local_hour is not None
            and self._in_night_window(local_hour)
            and float(motion_level) <= self.quiet_motion_threshold
        ):
            return "nocturnal_quiet"
        return None

    def calibrate(
        self,
        *,
        csi_samples: Mapping[str, float] | None = None,
        lqi_samples: Mapping[tuple[str, str], float] | None = None,
        reason: str = "manual",
        timestamp: float | None = None,
    ) -> dict[str, Any]:
        """Update CSI/LQI baselines (skipping masked links) and return status."""
        ts = float(time.time() if timestamp is None else timestamp)
        filtered_csi, filtered_lqi = self.filter_observations(csi_samples, lqi_samples)

        for link_id, val in filtered_csi.items():
            if link_id in self.csi_baseline:
                prev = self.csi_baseline[link_id]
                self.csi_baseline[link_id] = (
                    (1.0 - self.ema_alpha) * prev + self.ema_alpha * val
                )
            else:
                self.csi_baseline[link_id] = val

        for pair, val in filtered_lqi.items():
            if pair in self.lqi_baseline:
                prev = self.lqi_baseline[pair]
                self.lqi_baseline[pair] = (
                    (1.0 - self.ema_alpha) * prev + self.ema_alpha * val
                )
            else:
                self.lqi_baseline[pair] = val

        self.calibration_count += 1
        self.last_calibration_ts = round(ts, 3)
        self.last_calibration_reason = str(reason or "manual")

        return {
            "status": "calibrated",
            "reason": self.last_calibration_reason,
            "timestamp": self.last_calibration_ts,
            "calibration_count": self.calibration_count,
            "csi_links_updated": len(filtered_csi),
            "lqi_links_updated": len(filtered_lqi),
            "masked_disturbers": sorted(self.active_disturbers),
        }

    def status(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of the calibration state."""
        return {
            "calibration_count": self.calibration_count,
            "last_calibration_ts": self.last_calibration_ts,
            "last_calibration_reason": self.last_calibration_reason,
            "csi_baseline_count": len(self.csi_baseline),
            "lqi_baseline_count": len(self.lqi_baseline),
            "active_disturbers": sorted(self.active_disturbers),
        }
