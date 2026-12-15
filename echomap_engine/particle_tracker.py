"""Real-time constrained particle filter & RTI tracker for EchoMap (Phase 3)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
import time
from typing import Any, Mapping, Sequence

import numpy as np


@dataclass(frozen=True, slots=True)
class RadioLink:
    """Active radio link segment (Wi-Fi CSI or Zigbee LQI perturbation)."""

    link_id: str
    start: tuple[float, float]
    end: tuple[float, float]
    intensity: float
    kind: str = "csi"
    breathing_energy: float = 0.0


@dataclass(frozen=True, slots=True)
class DoorEvent:
    """Deterministic Zigbee door/window state and opening timestamp."""

    door_id: str
    is_open: bool = False
    last_opened_ts: float | None = None
    wall_id: str | None = None
    node_pair: tuple[str, str] | None = None
    position: tuple[float, float] | None = None
    area_ids: tuple[str, ...] = ()
    radius_m: float = 1.0

    def is_passable(self, timestamp: float | None, grace_s: float = 30.0) -> bool:
        """Return True if the door is open or was opened within grace_s seconds."""
        if self.is_open:
            return True
        if self.last_opened_ts is None or timestamp is None:
            return False
        elapsed = float(timestamp) - float(self.last_opened_ts)
        return 0.0 <= elapsed < float(grace_s)


@dataclass(frozen=True, slots=True)
class PlugState:
    """Deterministic Zigbee power plug reading for static presence support."""

    entity_id: str
    area_id: str
    power_w: float
    position: tuple[float, float] | None = None
    threshold_w: float | None = None


@dataclass(frozen=True, slots=True)
class _WallSegment:
    """Normalized internal wall representation."""

    wall_id: str
    start: tuple[float, float]
    end: tuple[float, float]
    attenuation_db: float
    wall_type: str
    node_pair: tuple[str, str] | None
    door_id: str | None
    area_ids: tuple[str, ...]


@dataclass(slots=True)
class _ObservationCluster:
    """Spatial cluster of simultaneous active radio links."""

    links: list[RadioLink]
    hx: float
    hy: float
    area_id: str | None
    has_zigbee: bool
    has_csi: bool


@dataclass(slots=True)
class _TargetTrack:
    """Internal particle filter state for one tracked occupant."""

    target_id: str
    particles: np.ndarray
    weights: np.ndarray
    x: float
    y: float
    accuracy_m: float
    state: str
    area_id: str | None
    last_update_ts: float
    last_active_ts: float
    ema_speed_mps: float = 0.0
    trail: deque[tuple[float, float, float]] = field(default_factory=deque)


def _as_point2d(raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        if "x" in raw and "y" in raw:
            try:
                x, y = float(raw["x"]), float(raw["y"])
                if math.isfinite(x) and math.isfinite(y):
                    return (x, y)
            except (TypeError, ValueError):
                return None
        return None
    if isinstance(raw, (tuple, list, np.ndarray)) and len(raw) >= 2:
        try:
            x, y = float(raw[0]), float(raw[1])
            if math.isfinite(x) and math.isfinite(y):
                return (x, y)
        except (TypeError, ValueError):
            return None
    return None


def _normalize_node_positions(
    node_positions: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> dict[str, tuple[float, float]]:
    if not node_positions:
        return {}
    result: dict[str, tuple[float, float]] = {}
    if isinstance(node_positions, Mapping):
        for nid, raw_pos in node_positions.items():
            pt = _as_point2d(raw_pos)
            if pt is not None and str(nid).strip():
                result[str(nid).strip()] = pt
        return result

    for entry in node_positions:
        if not isinstance(entry, Mapping):
            continue
        nid = str(entry.get("id", "")).strip()
        pt = _as_point2d(entry)
        if nid and pt is not None:
            result[nid] = pt
    return result


def _normalize_walls(inferred_walls: Sequence[Any] | None) -> list[_WallSegment]:
    if not inferred_walls:
        return []
    walls: list[_WallSegment] = []
    for idx, wall in enumerate(inferred_walls):
        if isinstance(wall, Mapping):
            start = _as_point2d(wall.get("from", wall.get("start")))
            end = _as_point2d(wall.get("to", wall.get("end")))
            if start is None or end is None:
                continue
            wall_id = str(wall.get("id") or wall.get("wall_id") or f"wall_{idx}")
            attenuation_db = float(wall.get("attenuation_db", 12.0))
            wall_type = str(wall.get("type", wall.get("wall_type", "partition")))
            raw_pair = wall.get("node_pair")
            node_pair: tuple[str, str] | None = None
            if isinstance(raw_pair, (tuple, list)) and len(raw_pair) == 2:
                node_pair = (str(raw_pair[0]), str(raw_pair[1]))
            door_id_raw = wall.get("door_id")
            door_id = str(door_id_raw) if door_id_raw is not None else None
            raw_areas = wall.get("area_ids", wall.get("areas", ()))
            area_ids = tuple(str(a) for a in raw_areas if str(a).strip())
            walls.append(
                _WallSegment(
                    wall_id=wall_id,
                    start=start,
                    end=end,
                    attenuation_db=attenuation_db,
                    wall_type=wall_type,
                    node_pair=node_pair,
                    door_id=door_id,
                    area_ids=area_ids,
                )
            )
            continue

        start = _as_point2d(getattr(wall, "start", None))
        end = _as_point2d(getattr(wall, "end", None))
        if start is None or end is None:
            continue
        raw_pair = getattr(wall, "node_pair", None)
        node_pair = (
            (str(raw_pair[0]), str(raw_pair[1]))
            if isinstance(raw_pair, (tuple, list)) and len(raw_pair) == 2
            else None
        )
        raw_areas = getattr(wall, "area_ids", ())
        area_ids = tuple(str(a) for a in raw_areas if str(a).strip())
        walls.append(
            _WallSegment(
                wall_id=str(getattr(wall, "wall_id", f"wall_{idx}")),
                start=start,
                end=end,
                attenuation_db=float(getattr(wall, "attenuation_db", 12.0)),
                wall_type=str(getattr(wall, "wall_type", "partition")),
                node_pair=node_pair,
                door_id=(
                    str(getattr(wall, "door_id"))
                    if getattr(wall, "door_id", None) is not None
                    else None
                ),
                area_ids=area_ids,
            )
        )
    return walls


def _normalize_doors(door_events: Sequence[Any] | None) -> list[DoorEvent]:
    if not door_events:
        return []
    doors: list[DoorEvent] = []
    for idx, raw in enumerate(door_events):
        if isinstance(raw, DoorEvent):
            doors.append(raw)
            continue
        if not isinstance(raw, Mapping):
            continue
        door_id = str(raw.get("door_id") or raw.get("entity_id") or f"door_{idx}")
        if "is_open" in raw:
            is_open = bool(raw["is_open"])
        else:
            state_str = str(raw.get("state", "closed")).strip().lower()
            is_open = state_str in {"on", "open", "true", "1"}

        last_opened_raw = raw.get("last_opened_ts", raw.get("opened_at"))
        last_opened_ts: float | None = None
        if last_opened_raw is not None:
            try:
                val = float(last_opened_raw)
                if math.isfinite(val):
                    last_opened_ts = val
            except (TypeError, ValueError):
                last_opened_ts = None

        raw_pair = raw.get("node_pair")
        node_pair: tuple[str, str] | None = None
        if isinstance(raw_pair, (tuple, list)) and len(raw_pair) == 2:
            node_pair = (str(raw_pair[0]), str(raw_pair[1]))

        raw_areas = raw.get("area_ids", raw.get("areas", ()))
        if isinstance(raw_areas, str):
            area_ids = (raw_areas,) if raw_areas.strip() else ()
        else:
            area_ids = tuple(str(a).strip() for a in raw_areas if str(a).strip())

        wall_id_raw = raw.get("wall_id")
        wall_id = str(wall_id_raw) if wall_id_raw is not None else None
        doors.append(
            DoorEvent(
                door_id=door_id,
                is_open=is_open,
                last_opened_ts=last_opened_ts,
                wall_id=wall_id,
                node_pair=node_pair,
                position=_as_point2d(raw.get("position")),
                area_ids=area_ids,
                radius_m=float(raw.get("radius_m", 1.0)),
            )
        )
    return doors


def _normalize_plugs(power_plugs: Sequence[Any] | None) -> list[PlugState]:
    if not power_plugs:
        return []
    plugs: list[PlugState] = []
    for idx, raw in enumerate(power_plugs):
        if isinstance(raw, PlugState):
            plugs.append(raw)
            continue
        if not isinstance(raw, Mapping):
            continue
        area_id = str(raw.get("area_id", "")).strip()
        if not area_id:
            continue
        try:
            power_w = float(raw.get("power_w", raw.get("power", 0.0)))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(power_w):
            continue
        thr_raw = raw.get("threshold_w")
        thr_val: float | None = None
        if thr_raw is not None:
            try:
                cand = float(thr_raw)
                if math.isfinite(cand):
                    thr_val = cand
            except (TypeError, ValueError):
                thr_val = None
        plugs.append(
            PlugState(
                entity_id=str(raw.get("entity_id") or f"plug_{idx}"),
                area_id=area_id,
                power_w=power_w,
                position=_as_point2d(raw.get("position")),
                threshold_w=thr_val,
            )
        )
    return plugs


def point_to_segment_distance(
    points: np.ndarray,
    seg_starts: np.ndarray,
    seg_ends: np.ndarray,
) -> np.ndarray:
    """Vectorized Euclidean distance from N points to M line segments -> (N, M)."""
    pts = np.asarray(points, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts[None, :]
    a = np.asarray(seg_starts, dtype=np.float64)
    b = np.asarray(seg_ends, dtype=np.float64)
    if a.ndim == 1:
        a = a[None, :]
        b = b[None, :]

    n_pts = pts.shape[0]
    m_seg = a.shape[0]
    if n_pts == 0 or m_seg == 0:
        return np.empty((n_pts, m_seg), dtype=np.float64)

    ab = b - a  # (M, 2)
    ab_len_sq = np.sum(ab * ab, axis=1)  # (M,)
    ap = pts[:, None, :] - a[None, :, :]  # (N, M, 2)
    dot = np.sum(ap * ab[None, :, :], axis=2)  # (N, M)

    safe_len_sq = np.where(ab_len_sq > 1e-12, ab_len_sq, 1.0)
    t = np.where(ab_len_sq[None, :] > 1e-12, dot / safe_len_sq[None, :], 0.0)
    t = np.clip(t, 0.0, 1.0)

    proj = a[None, :, :] + t[:, :, None] * ab[None, :, :]
    diff = pts[:, None, :] - proj
    return np.sqrt(np.sum(diff * diff, axis=2))


def _polygon_vertices(polygon: Sequence[Sequence[float]] | None) -> np.ndarray:
    if not polygon or len(polygon) < 3:
        return np.empty((0, 2), dtype=np.float64)
    pts = np.asarray(polygon, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] < 2:
        return np.empty((0, 2), dtype=np.float64)
    pts = pts[:, :2]
    if len(pts) >= 2 and np.allclose(pts[0], pts[-1], atol=1e-9):
        pts = pts[:-1]
    if len(pts) < 3:
        return np.empty((0, 2), dtype=np.float64)
    return pts


def points_in_polygon(
    points: np.ndarray,
    polygon: Sequence[Sequence[float]] | None,
    *,
    boundary_tol_m: float = 1e-6,
) -> np.ndarray:
    """Vectorized point-in-polygon check including boundary points."""
    pts = np.asarray(points, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts[None, :]
    n_pts = pts.shape[0]
    verts = _polygon_vertices(polygon)
    if n_pts == 0 or len(verts) < 3:
        return np.zeros(n_pts, dtype=bool)

    px = pts[:, 0]
    py = pts[:, 1]
    x1 = verts[:, 0]
    y1 = verts[:, 1]
    verts_next = np.roll(verts, -1, axis=0)
    x2 = verts_next[:, 0]
    y2 = verts_next[:, 1]

    # Ray casting along +x.
    cond_y = (y1[None, :] > py[:, None]) != (y2[None, :] > py[:, None])
    dy = y2 - y1
    safe_dy = np.where(np.abs(dy) > 1e-12, dy, 1.0)
    x_intersect = x1[None, :] + (py[:, None] - y1[None, :]) * (
        (x2 - x1)[None, :] / safe_dy[None, :]
    )
    crossings = cond_y & (px[:, None] < x_intersect)
    inside = (np.sum(crossings, axis=1) % 2) == 1

    # Boundary tolerance check.
    edge_dists = point_to_segment_distance(pts, verts, verts_next)
    on_boundary = np.min(edge_dists, axis=1) <= boundary_tol_m
    return inside | on_boundary


def segments_intersect_batch(
    p0: np.ndarray,
    p1: np.ndarray,
    w0: np.ndarray,
    w1: np.ndarray,
    *,
    eps: float = 1e-9,
) -> np.ndarray:
    """Vectorized 2D segment-segment intersection for N moves x M segments."""
    a0 = np.asarray(p0, dtype=np.float64)
    a1 = np.asarray(p1, dtype=np.float64)
    b0 = np.asarray(w0, dtype=np.float64)
    b1 = np.asarray(w1, dtype=np.float64)
    if a0.ndim == 1:
        a0 = a0[None, :]
        a1 = a1[None, :]
    if b0.ndim == 1:
        b0 = b0[None, :]
        b1 = b1[None, :]

    n_moves = a0.shape[0]
    m_walls = b0.shape[0]
    if n_moves == 0 or m_walls == 0:
        return np.zeros((n_moves, m_walls), dtype=bool)

    r = a1 - a0  # (N, 2)
    s = b1 - b0  # (M, 2)
    qp = b0[None, :, :] - a0[:, None, :]  # (N, M, 2)

    rxs = r[:, None, 0] * s[None, :, 1] - r[:, None, 1] * s[None, :, 0]
    qpxr = qp[:, :, 0] * r[:, None, 1] - qp[:, :, 1] * r[:, None, 0]
    qpxs = qp[:, :, 0] * s[None, :, 1] - qp[:, :, 1] * s[None, :, 0]

    non_parallel = np.abs(rxs) > eps
    safe_rxs = np.where(non_parallel, rxs, 1.0)
    t = np.where(non_parallel, qpxs / safe_rxs, -1.0)
    u = np.where(non_parallel, qpxr / safe_rxs, -1.0)

    intersect_cross = (
        non_parallel
        & (t >= -eps)
        & (t <= 1.0 + eps)
        & (u >= -eps)
        & (u <= 1.0 + eps)
    )

    # Collinear overlap check.
    collinear = (~non_parallel) & (np.abs(qpxr) <= eps) & (np.abs(qpxs) <= eps)
    if np.any(collinear):
        ax_min = np.minimum(a0[:, 0], a1[:, 0])[:, None] - eps
        ax_max = np.maximum(a0[:, 0], a1[:, 0])[:, None] + eps
        ay_min = np.minimum(a0[:, 1], a1[:, 1])[:, None] - eps
        ay_max = np.maximum(a0[:, 1], a1[:, 1])[:, None] + eps

        bx_min = np.minimum(b0[:, 0], b1[:, 0])[None, :] - eps
        bx_max = np.maximum(b0[:, 0], b1[:, 0])[None, :] + eps
        by_min = np.minimum(b0[:, 1], b1[:, 1])[None, :] - eps
        by_max = np.maximum(b0[:, 1], b1[:, 1])[None, :] + eps

        bbox_overlap = (
            (ax_min <= bx_max)
            & (ax_max >= bx_min)
            & (ay_min <= by_max)
            & (ay_max >= by_min)
        )
        intersect_collinear = collinear & bbox_overlap
    else:
        intersect_collinear = np.zeros((n_moves, m_walls), dtype=bool)

    return intersect_cross | intersect_collinear


def _segment_pair_min_distance(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> float:
    p0 = np.asarray([a0], dtype=np.float64)
    p1 = np.asarray([a1], dtype=np.float64)
    q0 = np.asarray([b0], dtype=np.float64)
    q1 = np.asarray([b1], dtype=np.float64)
    if bool(segments_intersect_batch(p0, p1, q0, q1)[0, 0]):
        return 0.0
    d_ab = point_to_segment_distance(np.asarray([a0, a1], dtype=np.float64), q0, q1)
    d_ba = point_to_segment_distance(np.asarray([b0, b1], dtype=np.float64), p0, p1)
    return float(min(np.min(d_ab), np.min(d_ba)))


def are_polygons_adjacent(
    poly_a: Sequence[Sequence[float]] | None,
    poly_b: Sequence[Sequence[float]] | None,
    *,
    tolerance_m: float = 0.25,
) -> bool:
    """Return True if two room polygons touch, overlap, or lie within tolerance_m."""
    va = _polygon_vertices(poly_a)
    vb = _polygon_vertices(poly_b)
    if len(va) < 3 or len(vb) < 3:
        return False
    va_next = np.roll(va, -1, axis=0)
    vb_next = np.roll(vb, -1, axis=0)
    if np.any(segments_intersect_batch(va, va_next, vb, vb_next)):
        return True
    if np.any(points_in_polygon(va, vb)) or np.any(points_in_polygon(vb, va)):
        return True
    d_ab = point_to_segment_distance(va, vb, vb_next)
    d_ba = point_to_segment_distance(vb, va, va_next)
    return float(min(np.min(d_ab), np.min(d_ba))) <= tolerance_m


def find_area_for_point(
    x: float,
    y: float,
    rooms: Sequence[Mapping[str, Any]] | None,
    *,
    boundary_fallback_m: float = 0.15,
) -> str | None:
    """Return the area_id whose polygon contains (x, y), or None."""
    if not rooms:
        return None
    pt = np.asarray([[float(x), float(y)]], dtype=np.float64)
    best_area: str | None = None
    best_edge_dist = float(boundary_fallback_m)

    for room in rooms:
        area_id = str(room.get("area_id", "")).strip()
        poly = room.get("polygon")
        if not area_id or not poly:
            continue
        if bool(points_in_polygon(pt, poly)[0]):
            return area_id
        verts = _polygon_vertices(poly)
        if len(verts) >= 3:
            verts_next = np.roll(verts, -1, axis=0)
            dist = float(np.min(point_to_segment_distance(pt, verts, verts_next)))
            if dist <= best_edge_dist:
                best_edge_dist = dist
                best_area = area_id
    return best_area


def _rooms_for_wall(
    wall: _WallSegment,
    rooms: Sequence[Mapping[str, Any]] | None,
) -> set[str]:
    """Identify room area_ids touching or separated by a wall segment."""
    matched: set[str] = set(wall.area_ids)
    if not rooms:
        return matched

    w0 = np.asarray([wall.start], dtype=np.float64)
    w1 = np.asarray([wall.end], dtype=np.float64)
    mid_x = 0.5 * (wall.start[0] + wall.end[0])
    mid_y = 0.5 * (wall.start[1] + wall.end[1])
    dx = wall.end[0] - wall.start[0]
    dy = wall.end[1] - wall.start[1]
    seg_len = math.hypot(dx, dy)
    if seg_len > 1e-6:
        nx, ny = -dy / seg_len, dx / seg_len
        probe_pts = np.asarray(
            [
                [mid_x + 0.3 * nx, mid_y + 0.3 * ny],
                [mid_x - 0.3 * nx, mid_y - 0.3 * ny],
            ],
            dtype=np.float64,
        )
    else:
        probe_pts = np.asarray([[mid_x, mid_y]], dtype=np.float64)

    for room in rooms:
        area_id = str(room.get("area_id", "")).strip()
        poly = room.get("polygon")
        if not area_id or not poly:
            continue
        if np.any(points_in_polygon(probe_pts, poly)):
            matched.add(area_id)
            continue
        verts = _polygon_vertices(poly)
        if len(verts) >= 3:
            verts_next = np.roll(verts, -1, axis=0)
            edge_dists = point_to_segment_distance(verts, w0, w1)
            wall_to_poly = point_to_segment_distance(
                np.asarray([wall.start, wall.end, [mid_x, mid_y]], dtype=np.float64),
                verts,
                verts_next,
            )
            if float(min(np.min(edge_dists), np.min(wall_to_poly))) <= 0.5:
                matched.add(area_id)
    return matched


def _door_matches_wall(
    door: DoorEvent,
    wall: _WallSegment,
    wall_rooms: set[str],
) -> bool:
    if door.wall_id is not None and door.wall_id == wall.wall_id:
        return True
    if wall.door_id is not None and door.door_id == wall.door_id:
        return True
    if door.node_pair is not None and wall.node_pair is not None:
        if tuple(sorted(door.node_pair)) == tuple(sorted(wall.node_pair)):
            return True
    if door.position is not None:
        dist = float(
            point_to_segment_distance(
                np.asarray([door.position], dtype=np.float64),
                np.asarray([wall.start], dtype=np.float64),
                np.asarray([wall.end], dtype=np.float64),
            )[0, 0]
        )
        if dist <= door.radius_m:
            return True
    if len(door.area_ids) >= 2 and wall_rooms:
        overlap = set(door.area_ids) & wall_rooms
        if len(overlap) >= 2:
            return True
    # Unscoped wildcard door applies to any wall.
    if (
        door.wall_id is None
        and door.node_pair is None
        and door.position is None
        and len(door.area_ids) == 0
    ):
        return True
    return False


def _blocking_walls(
    walls: Sequence[_WallSegment],
    doors: Sequence[DoorEvent],
    *,
    timestamp: float | None,
    door_grace_s: float,
    rooms: Sequence[Mapping[str, Any]] | None,
) -> list[_WallSegment]:
    if not walls:
        return []
    passable_doors = [d for d in doors if d.is_passable(timestamp, door_grace_s)]
    if not passable_doors:
        return list(walls)

    blocking: list[_WallSegment] = []
    for wall in walls:
        wall_rooms = _rooms_for_wall(wall, rooms)
        if any(_door_matches_wall(d, wall, wall_rooms) for d in passable_doors):
            continue
        blocking.append(wall)
    return blocking


def wall_collision(
    start: np.ndarray | Sequence[float],
    end: np.ndarray | Sequence[float],
    inferred_walls: Sequence[Any] | None,
    *,
    door_events: Sequence[Any] | None = None,
    timestamp: float | None = None,
    door_grace_s: float = 30.0,
    rooms: Sequence[Mapping[str, Any]] | None = None,
) -> bool | np.ndarray:
    """Check whether particle displacement(s) intersect any non-passable wall.

    Returns a Python bool for 1D inputs (2,) or a bool ndarray of shape (N,)
    for batched 2D inputs (N, 2).
    """
    p0 = np.asarray(start, dtype=np.float64)
    p1 = np.asarray(end, dtype=np.float64)
    single_mode = p0.ndim == 1 and p1.ndim == 1

    walls = _normalize_walls(inferred_walls)
    doors = _normalize_doors(door_events)
    active_walls = _blocking_walls(
        walls,
        doors,
        timestamp=timestamp,
        door_grace_s=door_grace_s,
        rooms=rooms,
    )

    if not active_walls:
        if single_mode:
            return False
        return np.zeros(p0.shape[0], dtype=bool)

    w0 = np.asarray([w.start for w in active_walls], dtype=np.float64)
    w1 = np.asarray([w.end for w in active_walls], dtype=np.float64)
    hits = segments_intersect_batch(p0, p1, w0, w1)
    collided = np.any(hits, axis=1)
    if single_mode:
        return bool(collided[0])
    return collided


def detect_active_rti_links(
    *,
    radio_links: Sequence[Any] | None = None,
    csi_links: Mapping[tuple[str, str], float] | None = None,
    zigbee_links: Mapping[tuple[str, str], float] | None = None,
    node_positions: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    csi_threshold: float = 0.05,
    zigbee_threshold: float = 5.0,
    activity_threshold: float = 0.05,
) -> list[RadioLink]:
    """Extract active RTI segments from CSI/Zigbee perturbation measurements."""
    positions = _normalize_node_positions(node_positions)
    active: list[RadioLink] = []

    if radio_links:
        for idx, raw in enumerate(radio_links):
            if isinstance(raw, RadioLink):
                if math.isfinite(raw.intensity) and raw.intensity >= activity_threshold:
                    active.append(
                        RadioLink(
                            link_id=raw.link_id,
                            start=raw.start,
                            end=raw.end,
                            intensity=min(5.0, max(0.05, float(raw.intensity))),
                            kind=raw.kind,
                            breathing_energy=max(0.0, float(raw.breathing_energy)),
                        )
                    )
                continue
            if not isinstance(raw, Mapping):
                continue

            kind = str(raw.get("kind", raw.get("type", "csi"))).strip().lower()
            if kind not in {"csi", "zigbee"}:
                kind = "csi"

            start = _as_point2d(raw.get("from", raw.get("start")))
            end = _as_point2d(raw.get("to", raw.get("end")))
            if (start is None or end is None) and "nodes" in raw:
                pair = raw.get("nodes")
                if isinstance(pair, (tuple, list)) and len(pair) == 2:
                    start = positions.get(str(pair[0]))
                    end = positions.get(str(pair[1]))
            if start is None or end is None:
                continue

            if "intensity" in raw or "activity" in raw:
                val = float(raw.get("intensity", raw.get("activity", 0.0)))
                thr = activity_threshold
                norm_intensity = val
            elif "delta_lqi" in raw or "lqi_drop" in raw:
                val = float(raw.get("delta_lqi", raw.get("lqi_drop", 0.0)))
                thr = zigbee_threshold
                norm_intensity = val / 25.0
                kind = "zigbee"
            else:
                val = float(raw.get("variance", raw.get("csi_variance", 0.0)))
                thr = csi_threshold
                norm_intensity = val * 4.0

            if not math.isfinite(val) or val < thr:
                continue

            breathing = float(raw.get("breathing_energy", 0.0))
            if not math.isfinite(breathing):
                breathing = 0.0

            active.append(
                RadioLink(
                    link_id=str(raw.get("link_id", raw.get("id", f"link_{idx}"))),
                    start=start,
                    end=end,
                    intensity=min(5.0, max(0.05, norm_intensity)),
                    kind=kind,
                    breathing_energy=max(0.0, breathing),
                )
            )

    if csi_links:
        for pair, raw_val in sorted(csi_links.items()):
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                continue
            a, b = str(pair[0]), str(pair[1])
            if a not in positions or b not in positions:
                continue
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val) or val < csi_threshold:
                continue
            active.append(
                RadioLink(
                    link_id=f"csi:{a}-{b}",
                    start=positions[a],
                    end=positions[b],
                    intensity=min(5.0, max(0.05, val * 4.0)),
                    kind="csi",
                )
            )

    if zigbee_links:
        for pair, raw_val in sorted(zigbee_links.items()):
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                continue
            a, b = str(pair[0]), str(pair[1])
            if a not in positions or b not in positions:
                continue
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val) or val < zigbee_threshold:
                continue
            active.append(
                RadioLink(
                    link_id=f"zigbee:{a}-{b}",
                    start=positions[a],
                    end=positions[b],
                    intensity=min(5.0, max(0.05, val / 25.0)),
                    kind="zigbee",
                )
            )

    return active


def compute_rti_likelihood(
    particles: np.ndarray,
    links: Sequence[RadioLink],
    *,
    sigma_csi_m: float = 0.65,
    sigma_zigbee_m: float = 0.95,
    gain: float = 2.5,
) -> np.ndarray:
    """Score particles against active RTI link segments via Gaussian line shadow."""
    pts = np.asarray(particles, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts[None, :]
    n_pts = pts.shape[0]
    if n_pts == 0 or not links:
        return np.ones(n_pts, dtype=np.float64)

    starts = np.asarray([lnk.start for lnk in links], dtype=np.float64)
    ends = np.asarray([lnk.end for lnk in links], dtype=np.float64)
    weights = np.asarray([lnk.intensity for lnk in links], dtype=np.float64)
    sigmas = np.asarray(
        [sigma_zigbee_m if lnk.kind == "zigbee" else sigma_csi_m for lnk in links],
        dtype=np.float64,
    )

    dists = point_to_segment_distance(pts, starts, ends)  # (N, K)
    gauss = np.exp(-0.5 * (dists / sigmas[None, :]) ** 2)
    score = np.sum(gauss * weights[None, :], axis=1)
    return np.exp(np.clip(gain * score, 0.0, 20.0))


def _extract_observed_signals(
    radio_observations: Mapping[str, Any] | None,
) -> tuple[dict[str, float], dict[str, float]]:
    if not radio_observations:
        return {}, {}
    csi_obs: dict[str, float] = {}
    lqi_obs: dict[str, float] = {}

    raw_csi = radio_observations.get("csi")
    if isinstance(raw_csi, Mapping):
        for k, v in raw_csi.items():
            try:
                fv = float(v)
                if math.isfinite(fv):
                    csi_obs[str(k)] = fv
            except (TypeError, ValueError):
                continue

    raw_lqi = radio_observations.get("lqi")
    if isinstance(raw_lqi, Mapping):
        for k, v in raw_lqi.items():
            try:
                fv = float(v)
                if math.isfinite(fv):
                    lqi_obs[str(k)] = fv
            except (TypeError, ValueError):
                continue

    return csi_obs, lqi_obs


def compute_fingerprint_likelihood(
    particles: np.ndarray,
    rooms: Sequence[Mapping[str, Any]] | None,
    radio_observations: Mapping[str, Any] | None,
    *,
    sigma_csi: float = 0.08,
    sigma_lqi: float = 25.0,
) -> np.ndarray:
    """Weight particles using calibrated per-room radio_fingerprint centroids."""
    pts = np.asarray(particles, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts[None, :]
    n_pts = pts.shape[0]
    mult = np.ones(n_pts, dtype=np.float64)
    if n_pts == 0 or not rooms or not radio_observations:
        return mult

    obs_csi, obs_lqi = _extract_observed_signals(radio_observations)
    if not obs_csi and not obs_lqi:
        return mult

    for room in rooms:
        poly = room.get("polygon")
        fp = room.get("radio_fingerprint")
        if not poly or not isinstance(fp, Mapping):
            continue

        fp_csi = fp.get("csi") if isinstance(fp.get("csi"), Mapping) else {}
        fp_lqi = fp.get("lqi") if isinstance(fp.get("lqi"), Mapping) else {}

        score_factor = 1.0
        has_overlap = False

        shared_csi = [k for k in obs_csi if k in fp_csi]
        if shared_csi:
            diffs = [obs_csi[k] - float(fp_csi[k]) for k in shared_csi]
            rmse_csi = math.sqrt(sum(d * d for d in diffs) / len(diffs))
            score_factor *= math.exp(-0.5 * (rmse_csi / sigma_csi) ** 2)
            has_overlap = True

        shared_lqi = [k for k in obs_lqi if k in fp_lqi]
        if shared_lqi:
            diffs = [obs_lqi[k] - float(fp_lqi[k]) for k in shared_lqi]
            rmse_lqi = math.sqrt(sum(d * d for d in diffs) / len(diffs))
            score_factor *= math.exp(-0.5 * (rmse_lqi / sigma_lqi) ** 2)
            has_overlap = True

        if has_overlap:
            mask = points_in_polygon(pts, poly)
            mult[mask] = np.maximum(mult[mask], 1e-6)
            mult[mask] = score_factor

    return np.clip(mult, 1e-4, 10.0)


def _systematic_resample(
    particles: np.ndarray,
    weights: np.ndarray,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(weights)
    cdf = np.cumsum(weights)
    cdf[-1] = 1.0
    start = float(rng.uniform(0.0, 1.0 / n))
    positions = start + np.arange(n, dtype=np.float64) / n
    indices = np.searchsorted(cdf, positions)
    indices = np.clip(indices, 0, n - 1)
    uniform_w = np.full(n, 1.0 / n, dtype=np.float64)
    return particles[indices].copy(), uniform_w


def _resolve_bounds(
    bounds: Mapping[str, Any] | None,
    rooms: Sequence[Mapping[str, Any]] | None,
    links: Sequence[RadioLink],
) -> tuple[float, float]:
    width_m = 0.0
    height_m = 0.0
    if bounds:
        width_m = float(bounds.get("width_m", 0.0) or 0.0)
        height_m = float(bounds.get("height_m", 0.0) or 0.0)
    if width_m > 0.0 and height_m > 0.0:
        return width_m, height_m

    xs: list[float] = [1.0]
    ys: list[float] = [1.0]
    if rooms:
        for room in rooms:
            for pt in room.get("polygon") or ():
                if len(pt) >= 2:
                    xs.append(float(pt[0]))
                    ys.append(float(pt[1]))
    for lnk in links:
        xs.extend((lnk.start[0], lnk.end[0]))
        ys.extend((lnk.start[1], lnk.end[1]))
    return max(width_m, max(xs), 1.0), max(height_m, max(ys), 1.0)


class ParticleTracker:
    """Constrained multi-target particle filter with Wasp-in-a-Box Zigbee fusion."""

    def __init__(
        self,
        *,
        num_particles: int = 250,
        trail_window_s: float = 10.0,
        door_grace_s: float = 30.0,
        plug_power_threshold_w: float = 15.0,
        breathing_threshold: float = 0.03,
        inactivity_timeout_s: float = 15.0,
        moving_speed_threshold_mps: float = 0.18,
        min_target_separation_m: float = 3.0,
        cluster_link_distance_m: float = 1.6,
        max_association_distance_m: float = 5.0,
        csi_only_spawn_confirm_steps: int = 2,
        seed: int | None = None,
    ) -> None:
        self.num_particles = max(20, int(num_particles))
        self.trail_window_s = float(trail_window_s)
        self.door_grace_s = float(door_grace_s)
        self.plug_power_threshold_w = float(plug_power_threshold_w)
        self.breathing_threshold = float(breathing_threshold)
        self.inactivity_timeout_s = float(inactivity_timeout_s)
        self.moving_speed_threshold_mps = float(moving_speed_threshold_mps)
        self.min_target_separation_m = float(min_target_separation_m)
        self.cluster_link_distance_m = float(cluster_link_distance_m)
        self.max_association_distance_m = float(max_association_distance_m)
        self.csi_only_spawn_confirm_steps = max(1, int(csi_only_spawn_confirm_steps))

        self._rng = np.random.default_rng(seed)
        self._tracks: dict[str, _TargetTrack] = {}
        self._next_person_idx: int = 1
        self._known_empty_sealed_rooms: set[str] = set()
        self._pending_csi_spawns: dict[str, tuple[int, float]] = {}

    @property
    def target_ids(self) -> list[str]:
        """Return active target IDs sorted by creation index."""
        return sorted(self._tracks.keys(), key=self._track_sort_key)

    @staticmethod
    def _track_sort_key(target_id: str) -> tuple[int, str]:
        suffix = target_id.removeprefix("person_")
        if suffix.isdigit():
            return (int(suffix), target_id)
        return (10**9, target_id)

    def _estimate_hotspot(
        self,
        links: Sequence[RadioLink],
        width_m: float,
        height_m: float,
        rooms: Sequence[Mapping[str, Any]] | None,
        radio_observations: Mapping[str, Any] | None,
    ) -> tuple[float, float]:
        xs = np.linspace(0.0, width_m, 25, dtype=np.float64)
        ys = np.linspace(0.0, height_m, 25, dtype=np.float64)
        gx, gy = np.meshgrid(xs, ys)
        grid = np.column_stack((gx.ravel(), gy.ravel()))

        midpoints = np.asarray(
            [
                [0.5 * (lnk.start[0] + lnk.end[0]), 0.5 * (lnk.start[1] + lnk.end[1])]
                for lnk in links
            ],
            dtype=np.float64,
        )
        candidates = np.vstack((grid, midpoints))
        scores = compute_rti_likelihood(candidates, links) * compute_fingerprint_likelihood(
            candidates, rooms, radio_observations
        )
        top_k = max(1, min(len(scores), max(5, int(0.05 * len(scores)))))
        top_idx = np.argsort(scores)[-top_k:]
        top_scores = scores[top_idx]
        total = float(np.sum(top_scores))
        if total <= 0.0:
            return float(np.mean(midpoints[:, 0])), float(np.mean(midpoints[:, 1]))
        hx = float(np.sum(candidates[top_idx, 0] * top_scores) / total)
        hy = float(np.sum(candidates[top_idx, 1] * top_scores) / total)
        return (
            min(width_m, max(0.0, hx)),
            min(height_m, max(0.0, hy)),
        )

    def _cluster_links(
        self,
        links: Sequence[RadioLink],
        *,
        width_m: float,
        height_m: float,
        walls: Sequence[_WallSegment],
        doors: Sequence[DoorEvent],
        timestamp: float,
        rooms: Sequence[Mapping[str, Any]] | None,
        radio_observations: Mapping[str, Any] | None,
    ) -> list[_ObservationCluster]:
        if not links:
            return []

        n = len(links)
        adj: list[list[int]] = [[] for _ in range(n)]
        mids = [
            (0.5 * (lnk.start[0] + lnk.end[0]), 0.5 * (lnk.start[1] + lnk.end[1]))
            for lnk in links
        ]
        for i in range(n):
            for j in range(i + 1, n):
                seg_dist = _segment_pair_min_distance(
                    links[i].start, links[i].end, links[j].start, links[j].end
                )
                if seg_dist > self.cluster_link_distance_m:
                    continue
                if bool(
                    wall_collision(
                        mids[i],
                        mids[j],
                        walls,
                        door_events=doors,
                        timestamp=timestamp,
                        door_grace_s=self.door_grace_s,
                        rooms=rooms,
                    )
                ):
                    continue
                adj[i].append(j)
                adj[j].append(i)

        visited = [False] * n
        clusters: list[_ObservationCluster] = []
        room_polys = {
            str(r.get("area_id")): r.get("polygon")
            for r in (rooms or ())
            if r.get("area_id") and r.get("polygon")
        }

        for i in range(n):
            if visited[i]:
                continue
            comp: list[RadioLink] = []
            stack = [i]
            visited[i] = True
            while stack:
                cur = stack.pop()
                comp.append(links[cur])
                for nxt in adj[cur]:
                    if not visited[nxt]:
                        visited[nxt] = True
                        stack.append(nxt)

            hx, hy = self._estimate_hotspot(
                comp, width_m, height_m, rooms, radio_observations
            )
            area_id = find_area_for_point(hx, hy, rooms)
            clusters.append(
                _ObservationCluster(
                    links=comp,
                    hx=hx,
                    hy=hy,
                    area_id=area_id,
                    has_zigbee=any(lnk.kind == "zigbee" for lnk in comp),
                    has_csi=any(lnk.kind == "csi" for lnk in comp),
                )
            )

        # Merge nearby clusters ONLY if in same/adjacent rooms without blocking walls.
        merged = True
        while merged and len(clusters) > 1:
            merged = False
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    ca, cb = clusters[i], clusters[j]
                    dist = math.hypot(ca.hx - cb.hx, ca.hy - cb.hy)
                    if dist >= self.min_target_separation_m:
                        continue
                    if bool(
                        wall_collision(
                            (ca.hx, ca.hy),
                            (cb.hx, cb.hy),
                            walls,
                            door_events=doors,
                            timestamp=timestamp,
                            door_grace_s=self.door_grace_s,
                            rooms=rooms,
                        )
                    ):
                        continue
                    if ca.area_id and cb.area_id and ca.area_id != cb.area_id:
                        poly_a = room_polys.get(ca.area_id)
                        poly_b = room_polys.get(cb.area_id)
                        if poly_a and poly_b and not are_polygons_adjacent(poly_a, poly_b):
                            continue

                    combined_links = ca.links + cb.links
                    hx, hy = self._estimate_hotspot(
                        combined_links, width_m, height_m, rooms, radio_observations
                    )
                    clusters[i] = _ObservationCluster(
                        links=combined_links,
                        hx=hx,
                        hy=hy,
                        area_id=find_area_for_point(hx, hy, rooms),
                        has_zigbee=ca.has_zigbee or cb.has_zigbee,
                        has_csi=ca.has_csi or cb.has_csi,
                    )
                    clusters.pop(j)
                    merged = True
                    break
                if merged:
                    break

        return clusters

    @staticmethod
    def _doors_for_area(
        area_id: str | None,
        doors: Sequence[DoorEvent],
        room_polygons: Mapping[str, Any],
    ) -> list[DoorEvent]:
        if not area_id:
            return []
        matched: list[DoorEvent] = []
        poly = room_polygons.get(area_id)
        verts = _polygon_vertices(poly) if poly else np.empty((0, 2), dtype=np.float64)
        verts_next = np.roll(verts, -1, axis=0) if len(verts) >= 3 else verts

        for door in doors:
            if area_id in door.area_ids:
                matched.append(door)
                continue
            if door.position is not None and len(verts) >= 3:
                pt = np.asarray([door.position], dtype=np.float64)
                if bool(points_in_polygon(pt, poly)[0]):
                    matched.append(door)
                    continue
                edge_dist = float(np.min(point_to_segment_distance(pt, verts, verts_next)))
                if edge_dist <= door.radius_m:
                    matched.append(door)
                    continue
            if (
                door.wall_id is None
                and door.node_pair is None
                and door.position is None
                and len(door.area_ids) == 0
            ):
                matched.append(door)
        return matched

    def _is_room_door_passable(
        self,
        area_id: str | None,
        doors: Sequence[DoorEvent],
        room_polygons: Mapping[str, Any],
        timestamp: float,
    ) -> bool:
        area_doors = self._doors_for_area(area_id, doors, room_polygons)
        return any(d.is_passable(timestamp, self.door_grace_s) for d in area_doors)

    def _has_active_plug(self, area_id: str | None, plugs: Sequence[PlugState]) -> PlugState | None:
        if not area_id:
            return None
        for plug in plugs:
            if plug.area_id != area_id:
                continue
            thr = plug.threshold_w if plug.threshold_w is not None else self.plug_power_threshold_w
            if plug.power_w > thr:
                return plug
        return None

    def _area_breathing_energy(
        self,
        area_id: str | None,
        breathing_by_area: Mapping[str, float] | None,
        links: Sequence[RadioLink],
        rooms: Sequence[Mapping[str, Any]] | None,
    ) -> float:
        if not area_id:
            return 0.0
        best = 0.0
        if breathing_by_area and area_id in breathing_by_area:
            try:
                val = float(breathing_by_area[area_id])
                if math.isfinite(val):
                    best = max(best, val)
            except (TypeError, ValueError):
                pass
        for lnk in links:
            if lnk.breathing_energy <= 0.0:
                continue
            mid_x = 0.5 * (lnk.start[0] + lnk.end[0])
            mid_y = 0.5 * (lnk.start[1] + lnk.end[1])
            if find_area_for_point(mid_x, mid_y, rooms) == area_id:
                best = max(best, lnk.breathing_energy)
        return best

    def _apply_bounded_motion(
        self,
        particles: np.ndarray,
        *,
        sigma_m: float,
        width_m: float,
        height_m: float,
        walls: Sequence[_WallSegment],
        doors: Sequence[DoorEvent],
        timestamp: float,
        rooms: Sequence[Mapping[str, Any]] | None,
        explore_fraction: float = 0.15,
        restrict_polygon: Any | None = None,
    ) -> np.ndarray:
        n = particles.shape[0]
        prev = particles
        scale = np.full((n, 1), sigma_m, dtype=np.float64)
        if explore_fraction > 0.0:
            explore_n = max(1, int(round(explore_fraction * n)))
            scale[:explore_n, 0] = 2.0 * sigma_m

        def _valid_mask(cand: np.ndarray) -> np.ndarray:
            blocked = wall_collision(
                prev,
                cand,
                walls,
                door_events=doors,
                timestamp=timestamp,
                door_grace_s=self.door_grace_s,
                rooms=rooms,
            )
            ok = ~np.asarray(blocked, dtype=bool)
            if restrict_polygon is not None:
                ok = ok & points_in_polygon(cand, restrict_polygon)
            return ok

        candidate = prev + self._rng.normal(0.0, 1.0, size=(n, 2)) * scale
        candidate[:, 0] = np.clip(candidate[:, 0], 0.0, width_m)
        candidate[:, 1] = np.clip(candidate[:, 1], 0.0, height_m)
        accepted = _valid_mask(candidate)

        for _ in range(2):
            if np.all(accepted):
                break
            bad = ~accepted
            retry = prev[bad] + self._rng.normal(0.0, 0.5 * sigma_m, size=(int(np.sum(bad)), 2))
            retry[:, 0] = np.clip(retry[:, 0], 0.0, width_m)
            retry[:, 1] = np.clip(retry[:, 1], 0.0, height_m)
            retry_blocked = wall_collision(
                prev[bad],
                retry,
                walls,
                door_events=doors,
                timestamp=timestamp,
                door_grace_s=self.door_grace_s,
                rooms=rooms,
            )
            retry_ok = ~np.asarray(retry_blocked, dtype=bool)
            if restrict_polygon is not None:
                retry_ok = retry_ok & points_in_polygon(retry, restrict_polygon)
            bad_indices = np.flatnonzero(bad)
            accepted_indices = bad_indices[retry_ok]
            candidate[accepted_indices] = retry[retry_ok]
            accepted[accepted_indices] = True

        return np.where(accepted[:, None], candidate, prev)

    @staticmethod
    def _summarize_particles(
        particles: np.ndarray,
        weights: np.ndarray,
        rooms: Sequence[Mapping[str, Any]] | None,
    ) -> tuple[float, float, float, str | None]:
        w_sum = float(np.sum(weights))
        if w_sum <= 0.0:
            weights = np.full(len(particles), 1.0 / len(particles), dtype=np.float64)
        else:
            weights = weights / w_sum

        x = float(np.sum(particles[:, 0] * weights))
        y = float(np.sum(particles[:, 1] * weights))
        var_x = float(np.sum(weights * (particles[:, 0] - x) ** 2))
        var_y = float(np.sum(weights * (particles[:, 1] - y) ** 2))
        accuracy_m = min(5.0, max(0.25, math.sqrt(max(0.0, var_x + var_y))))
        area_id = find_area_for_point(x, y, rooms)
        return x, y, accuracy_m, area_id

    def _trim_and_append_trail(
        self,
        trail: deque[tuple[float, float, float]],
        timestamp: float,
        x: float,
        y: float,
    ) -> None:
        trail.append((timestamp, x, y))
        cutoff = timestamp - self.trail_window_s
        while trail and trail[0][0] < cutoff:
            trail.popleft()

    def _spawn_track(
        self,
        cluster: _ObservationCluster,
        *,
        width_m: float,
        height_m: float,
        rooms: Sequence[Mapping[str, Any]] | None,
        room_polygons: Mapping[str, Any],
        radio_observations: Mapping[str, Any] | None,
        timestamp: float,
    ) -> _TargetTrack:
        target_id = f"person_{self._next_person_idx}"
        self._next_person_idx += 1

        n = self.num_particles
        particles = np.column_stack(
            (
                np.clip(self._rng.normal(cluster.hx, 0.35, size=n), 0.0, width_m),
                np.clip(self._rng.normal(cluster.hy, 0.35, size=n), 0.0, height_m),
            )
        )
        poly = room_polygons.get(cluster.area_id) if cluster.area_id else None
        if poly is not None:
            inside = points_in_polygon(particles, poly)
            if not np.all(inside):
                particles = np.where(
                    inside[:, None],
                    particles,
                    np.asarray([cluster.hx, cluster.hy], dtype=np.float64),
                )

        likelihood = compute_rti_likelihood(particles, cluster.links) * compute_fingerprint_likelihood(
            particles, rooms, radio_observations
        )
        w_sum = float(np.sum(likelihood))
        weights = (
            likelihood / w_sum
            if w_sum > 0.0 and np.all(np.isfinite(likelihood))
            else np.full(n, 1.0 / n, dtype=np.float64)
        )
        ess = 1.0 / float(np.sum(weights * weights))
        if ess < 0.5 * n:
            particles, weights = _systematic_resample(particles, weights, self._rng)

        x, y, accuracy_m, area_id = self._summarize_particles(particles, weights, rooms)
        trail: deque[tuple[float, float, float]] = deque()
        self._trim_and_append_trail(trail, timestamp, x, y)
        return _TargetTrack(
            target_id=target_id,
            particles=particles,
            weights=weights,
            x=x,
            y=y,
            accuracy_m=accuracy_m,
            state="moving",
            area_id=area_id or cluster.area_id,
            last_update_ts=timestamp,
            last_active_ts=timestamp,
            ema_speed_mps=self.moving_speed_threshold_mps,
            trail=trail,
        )

    def step(
        self,
        *,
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
    ) -> list[dict[str, Any]]:
        """Advance the particle filter by one step and return target JSON dicts."""
        ts = float(time.time() if timestamp is None else timestamp)
        walls = _normalize_walls(inferred_walls)
        doors = _normalize_doors(door_events)
        plugs = _normalize_plugs(power_plugs)
        active_links = detect_active_rti_links(
            radio_links=radio_links,
            csi_links=csi_links,
            zigbee_links=zigbee_links,
            node_positions=node_positions,
        )
        width_m, height_m = _resolve_bounds(bounds, rooms, active_links)
        room_polygons = {
            str(r.get("area_id")): r.get("polygon")
            for r in (rooms or ())
            if r.get("area_id") and r.get("polygon")
        }

        clusters = self._cluster_links(
            active_links,
            width_m=width_m,
            height_m=height_m,
            walls=walls,
            doors=doors,
            timestamp=ts,
            rooms=rooms,
            radio_observations=radio_observations,
        )

        # 1. Greedy nearest-neighbor data association gated by wall_collision.
        candidate_pairs: list[tuple[float, str, int]] = []
        for tid, track in self._tracks.items():
            for c_idx, cluster in enumerate(clusters):
                dist = math.hypot(track.x - cluster.hx, track.y - cluster.hy)
                if dist > self.max_association_distance_m:
                    continue
                if bool(
                    wall_collision(
                        (track.x, track.y),
                        (cluster.hx, cluster.hy),
                        walls,
                        door_events=doors,
                        timestamp=ts,
                        door_grace_s=self.door_grace_s,
                        rooms=rooms,
                    )
                ):
                    continue
                candidate_pairs.append((dist, tid, c_idx))

        candidate_pairs.sort(key=lambda item: item[0])
        matched_tracks: dict[str, int] = {}
        matched_clusters: set[int] = set()
        for _, tid, c_idx in candidate_pairs:
            if tid in matched_tracks or c_idx in matched_clusters:
                continue
            matched_tracks[tid] = c_idx
            matched_clusters.add(c_idx)

        had_existing_tracks = len(self._tracks) > 0
        expired_track_ids: list[str] = []

        # 2. Update matched tracks & handle unmatched tracks (Wasp-in-a-Box / expiry).
        for tid, track in list(self._tracks.items()):
            dt = max(0.0, ts - track.last_update_ts)
            if tid in matched_tracks:
                cluster = clusters[matched_tracks[tid]]
                sigma = max(0.45, 1.5 * max(dt, 0.2))
                track.particles = self._apply_bounded_motion(
                    track.particles,
                    sigma_m=sigma,
                    width_m=width_m,
                    height_m=height_m,
                    walls=walls,
                    doors=doors,
                    timestamp=ts,
                    rooms=rooms,
                    explore_fraction=0.15,
                )
                likelihood = compute_rti_likelihood(
                    track.particles, cluster.links
                ) * compute_fingerprint_likelihood(
                    track.particles, rooms, radio_observations
                )
                new_weights = track.weights * likelihood
                w_sum = float(np.sum(new_weights))
                if w_sum > 0.0 and np.all(np.isfinite(new_weights)):
                    track.weights = new_weights / w_sum
                else:
                    track.weights = np.full(
                        self.num_particles, 1.0 / self.num_particles, dtype=np.float64
                    )

                ess = 1.0 / float(np.sum(track.weights * track.weights))
                if ess < 0.5 * self.num_particles:
                    track.particles, track.weights = _systematic_resample(
                        track.particles, track.weights, self._rng
                    )

                prev_x, prev_y = track.x, track.y
                nx, ny, accuracy_m, area_id = self._summarize_particles(
                    track.particles, track.weights, rooms
                )
                inst_speed = math.hypot(nx - prev_x, ny - prev_y) / max(dt, 0.05)
                track.ema_speed_mps = 0.6 * inst_speed + 0.4 * track.ema_speed_mps
                track.state = (
                    "moving"
                    if track.ema_speed_mps >= self.moving_speed_threshold_mps
                    else "static"
                )
                track.x, track.y = nx, ny
                track.accuracy_m = accuracy_m
                track.area_id = area_id
                track.last_update_ts = ts
                track.last_active_ts = ts
                self._trim_and_append_trail(track.trail, ts, nx, ny)
            else:
                area_id = track.area_id
                area_doors = self._doors_for_area(area_id, doors, room_polygons)
                door_passable = any(
                    d.is_passable(ts, self.door_grace_s) for d in area_doors
                )
                breathing = self._area_breathing_energy(
                    area_id, breathing_by_area, active_links, rooms
                )
                active_plug = self._has_active_plug(area_id, plugs)
                wasp_confirmed = (
                    area_id is not None
                    and not door_passable
                    and (breathing >= self.breathing_threshold or active_plug is not None)
                )

                if wasp_confirmed:
                    restrict_poly = room_polygons.get(area_id) if area_id else None
                    track.particles = self._apply_bounded_motion(
                        track.particles,
                        sigma_m=0.03,
                        width_m=width_m,
                        height_m=height_m,
                        walls=walls,
                        doors=doors,
                        timestamp=ts,
                        rooms=rooms,
                        explore_fraction=0.0,
                        restrict_polygon=restrict_poly,
                    )
                    likelihood = compute_fingerprint_likelihood(
                        track.particles, rooms, radio_observations
                    )
                    if active_plug is not None and active_plug.position is not None:
                        px, py = active_plug.position
                        d2 = (track.particles[:, 0] - px) ** 2 + (
                            track.particles[:, 1] - py
                        ) ** 2
                        likelihood = likelihood * np.exp(-0.5 * d2 / (1.2**2))

                    new_weights = track.weights * likelihood
                    w_sum = float(np.sum(new_weights))
                    if w_sum > 0.0 and np.all(np.isfinite(new_weights)):
                        track.weights = new_weights / w_sum
                    ess = 1.0 / float(np.sum(track.weights * track.weights))
                    if ess < 0.5 * self.num_particles:
                        track.particles, track.weights = _systematic_resample(
                            track.particles, track.weights, self._rng
                        )

                    nx, ny, accuracy_m, resolved_area = self._summarize_particles(
                        track.particles, track.weights, rooms
                    )
                    track.x, track.y = nx, ny
                    track.accuracy_m = accuracy_m
                    track.area_id = resolved_area or area_id
                    track.ema_speed_mps = 0.0
                    track.state = "static"
                    track.last_update_ts = ts
                    track.last_active_ts = ts
                    self._trim_and_append_trail(track.trail, ts, nx, ny)
                else:
                    if (ts - track.last_active_ts) > self.inactivity_timeout_s:
                        expired_track_ids.append(tid)
                        continue
                    track.particles = self._apply_bounded_motion(
                        track.particles,
                        sigma_m=0.06,
                        width_m=width_m,
                        height_m=height_m,
                        walls=walls,
                        doors=doors,
                        timestamp=ts,
                        rooms=rooms,
                        explore_fraction=0.0,
                    )
                    nx, ny, accuracy_m, resolved_area = self._summarize_particles(
                        track.particles, track.weights, rooms
                    )
                    track.x, track.y = nx, ny
                    track.accuracy_m = accuracy_m
                    track.area_id = resolved_area
                    track.ema_speed_mps *= 0.5
                    if track.ema_speed_mps < self.moving_speed_threshold_mps:
                        track.state = "static"
                    track.last_update_ts = ts
                    self._trim_and_append_trail(track.trail, ts, nx, ny)

        for tid in expired_track_ids:
            self._tracks.pop(tid, None)

        # 3. Unmatched clusters: spawn new targets or reject isolated CSI spikes.
        occupied_areas = {t.area_id for t in self._tracks.values() if t.area_id is not None}
        cluster_areas = {c.area_id for c in clusters if c.area_id is not None}

        for c_idx, cluster in enumerate(clusters):
            if c_idx in matched_clusters:
                continue
            area_id = cluster.area_id
            area_doors = self._doors_for_area(area_id, doors, room_polygons)
            door_passable = any(
                d.is_passable(ts, self.door_grace_s) for d in area_doors
            )
            has_door_sensor = len(area_doors) > 0
            active_plug = self._has_active_plug(area_id, plugs)

            is_empty_room_csi_only = (
                area_id is not None
                and area_id not in occupied_areas
                and not cluster.has_zigbee
                and active_plug is None
                and not door_passable
            )
            if is_empty_room_csi_only:
                if has_door_sensor and (
                    area_id in self._known_empty_sealed_rooms or had_existing_tracks
                ):
                    self._pending_csi_spawns.pop(area_id, None)
                    continue

                prev_count, prev_ts = self._pending_csi_spawns.get(area_id, (0, ts))
                count = prev_count + 1 if (ts - prev_ts) <= 1.5 else 1
                self._pending_csi_spawns[area_id] = (count, ts)
                if count < self.csi_only_spawn_confirm_steps:
                    continue
                self._pending_csi_spawns.pop(area_id, None)

            new_track = self._spawn_track(
                cluster,
                width_m=width_m,
                height_m=height_m,
                rooms=rooms,
                room_polygons=room_polygons,
                radio_observations=radio_observations,
                timestamp=ts,
            )
            self._tracks[new_track.target_id] = new_track
            if new_track.area_id is not None:
                occupied_areas.add(new_track.area_id)

        # 4. Track empty rooms with closed doors to block subsequent isolated CSI spikes.
        for area_id in room_polygons:
            area_doors = self._doors_for_area(area_id, doors, room_polygons)
            door_passable = any(
                d.is_passable(ts, self.door_grace_s) for d in area_doors
            )
            if door_passable:
                self._known_empty_sealed_rooms.discard(area_id)
            elif (
                area_doors
                and area_id not in occupied_areas
                and area_id not in cluster_areas
            ):
                self._known_empty_sealed_rooms.add(area_id)

        return [
            {
                "id": track.target_id,
                "x": round(track.x, 3),
                "y": round(track.y, 3),
                "accuracy_m": round(track.accuracy_m, 3),
                "state": track.state,
                "area_id": track.area_id,
                "trail": [[round(tx, 3), round(ty, 3)] for _, tx, ty in track.trail],
            }
            for track in (self._tracks[tid] for tid in self.target_ids)
        ]
