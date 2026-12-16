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
    floor_id: str | None = None
    nodes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StairPortal:
    """Staircase portal allowing controlled transitions between two floors."""

    stair_id: str
    x: float
    y: float
    from_floor: str
    to_floor: str
    radius_m: float = 1.2

    def connects(self, floor_a: str | None, floor_b: str | None) -> bool:
        """Return True if this portal connects floor_a and floor_b in either direction."""
        if not floor_a or not floor_b or floor_a == floor_b:
            return False
        return {floor_a, floor_b} == {self.from_floor, self.to_floor}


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
    floor_id: str | None = None
    floor_ids: tuple[str, ...] = ()
    is_entry_door: bool = False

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
    floor_id: str | None = None


@dataclass(slots=True)
class _ObservationCluster:
    """Spatial cluster of simultaneous active radio links."""

    links: list[RadioLink]
    hx: float
    hy: float
    area_id: str | None
    has_zigbee: bool
    has_csi: bool
    floor_id: str | None = None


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
    z: float = 0.0
    floor_id: str | None = None
    ema_speed_mps: float = 0.0
    trail: deque[tuple[float, float, float]] = field(default_factory=deque)
    detected_by: list[str] = field(default_factory=list)
    primary_sensor: str | None = None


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


def _normalize_node_floors(
    node_positions: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> dict[str, str | None]:
    if not node_positions:
        return {}
    floors: dict[str, str | None] = {}
    if isinstance(node_positions, Mapping):
        for nid, raw_pos in node_positions.items():
            nid_str = str(nid).strip()
            if not nid_str:
                continue
            if isinstance(raw_pos, Mapping):
                raw_fid = raw_pos.get("floor_id")
                floors[nid_str] = str(raw_fid).strip() if raw_fid else None
        return floors

    for entry in node_positions:
        if not isinstance(entry, Mapping):
            continue
        nid = str(entry.get("id", "")).strip()
        if not nid:
            continue
        raw_fid = entry.get("floor_id")
        floors[nid] = str(raw_fid).strip() if raw_fid else None
    return floors


def _normalize_stairs(stairs: Sequence[Any] | None) -> list[StairPortal]:
    if not stairs:
        return []
    portals: list[StairPortal] = []
    for idx, raw in enumerate(stairs):
        if isinstance(raw, StairPortal):
            portals.append(raw)
            continue
        if not isinstance(raw, Mapping):
            continue
        from_floor = str(raw.get("from_floor") or "").strip()
        to_floor = str(raw.get("to_floor") or "").strip()
        if not from_floor or not to_floor:
            continue
        pt = _as_point2d(raw)
        if pt is None:
            continue
        try:
            radius_m = float(raw.get("radius_m", 1.2))
        except (TypeError, ValueError):
            radius_m = 1.2
        if not math.isfinite(radius_m) or radius_m <= 0.0:
            radius_m = 1.2
        portals.append(
            StairPortal(
                stair_id=str(raw.get("id") or raw.get("stair_id") or f"stair_{idx}").strip(),
                x=pt[0],
                y=pt[1],
                from_floor=from_floor,
                to_floor=to_floor,
                radius_m=max(0.1, radius_m),
            )
        )
    return portals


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
            raw_floor = wall.get("floor_id")
            floor_id = str(raw_floor).strip() if raw_floor else None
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
                    floor_id=floor_id,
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
        raw_floor = getattr(wall, "floor_id", None)
        floor_id = str(raw_floor).strip() if raw_floor else None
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
                floor_id=floor_id,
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
            area_ids = (raw_areas.strip(),) if raw_areas.strip() else ()
        else:
            area_ids = tuple(str(a).strip() for a in raw_areas if str(a).strip())
        if not area_ids and raw.get("area_id"):
            single_area = str(raw.get("area_id")).strip()
            if single_area:
                area_ids = (single_area,)

        raw_floor = raw.get("floor_id")
        floor_id = str(raw_floor).strip() if raw_floor else None
        raw_floors = raw.get("floor_ids", raw.get("floors", ()))
        if isinstance(raw_floors, str):
            floor_ids = (raw_floors.strip(),) if raw_floors.strip() else ()
        else:
            floor_ids = tuple(str(f).strip() for f in raw_floors if str(f).strip())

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
                floor_id=floor_id,
                floor_ids=floor_ids,
                is_entry_door=bool(raw.get("is_entry_door", False)),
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
    floor_id: str | None = None,
) -> str | None:
    """Return the area_id whose polygon contains (x, y) on the matching floor, or None."""
    if not rooms:
        return None
    if floor_id is not None:
        same_floor = [
            r for r in rooms if isinstance(r, Mapping) and r.get("floor_id") == floor_id
        ]
        candidate_groups: tuple[Sequence[Mapping[str, Any]], ...] = (same_floor,)
    else:
        unassigned_rooms = [
            r for r in rooms if isinstance(r, Mapping) and not r.get("floor_id")
        ]
        candidate_groups = (unassigned_rooms,)

    pt = np.asarray([[float(x), float(y)]], dtype=np.float64)
    for group in candidate_groups:
        if not group:
            continue
        best_area: str | None = None
        best_edge_dist = float(boundary_fallback_m)
        for room in group:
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
        if best_area is not None:
            return best_area
    return None


def _rooms_for_floor(
    rooms: Sequence[Mapping[str, Any]] | None,
    floor_id: str | None,
) -> list[Mapping[str, Any]]:
    if not rooms:
        return []
    if floor_id is None:
        return list(rooms)
    matched = [
        r
        for r in rooms
        if isinstance(r, Mapping) and (r.get("floor_id") in (floor_id, None))
    ]
    return matched


def _walls_for_floor(
    walls: Sequence[_WallSegment],
    floor_id: str | None,
) -> list[_WallSegment]:
    if not walls or floor_id is None:
        return list(walls)
    return [w for w in walls if w.floor_id is None or w.floor_id == floor_id]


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


def _extract_link_nodes(raw: Mapping[str, Any]) -> tuple[str, ...]:
    """Extract deduplicated sensor/node identifiers from a raw radio link mapping."""
    seen: list[str] = []
    for key in ("nodes", "sensors", "sensor_id"):
        val = raw.get(key)
        if val is None:
            continue
        if isinstance(val, str):
            item = val.strip()
            if item and item not in seen:
                seen.append(item)
        elif isinstance(val, Sequence) and not isinstance(val, (bytes, bytearray)):
            for raw_item in val:
                item = str(raw_item).strip()
                if item and item not in seen:
                    seen.append(item)
    return tuple(seen)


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
    node_floors = _normalize_node_floors(node_positions)
    active: list[RadioLink] = []

    def _pair_floor(a: str, b: str) -> str | None:
        fa = node_floors.get(a)
        fb = node_floors.get(b)
        if fa and fb and fa == fb:
            return fa
        return None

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
                            floor_id=raw.floor_id,
                            nodes=tuple(
                                str(n).strip() for n in raw.nodes if str(n).strip()
                            ),
                        )
                    )
                continue
            if not isinstance(raw, Mapping):
                continue

            kind = str(raw.get("kind", raw.get("type", "csi"))).strip().lower()
            if kind not in {"csi", "zigbee"}:
                kind = "csi"

            raw_floor = raw.get("floor_id")
            link_floor = str(raw_floor).strip() if raw_floor else None
            start = _as_point2d(raw.get("from", raw.get("start")))
            end = _as_point2d(raw.get("to", raw.get("end")))
            link_nodes = _extract_link_nodes(raw)
            if (start is None or end is None) and "nodes" in raw:
                pair = raw.get("nodes")
                if isinstance(pair, (tuple, list)) and len(pair) == 2:
                    na, nb = str(pair[0]), str(pair[1])
                    start = positions.get(na)
                    end = positions.get(nb)
                    if link_floor is None:
                        link_floor = _pair_floor(na, nb)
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
                    floor_id=link_floor,
                    nodes=link_nodes,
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
                    floor_id=_pair_floor(a, b),
                    nodes=(a, b),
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
                    floor_id=_pair_floor(a, b),
                    nodes=(a, b),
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
                fi = links[i].floor_id
                fj = links[j].floor_id
                if fi is not None and fj is not None and fi != fj:
                    continue
                seg_dist = _segment_pair_min_distance(
                    links[i].start, links[i].end, links[j].start, links[j].end
                )
                if seg_dist > self.cluster_link_distance_m:
                    continue
                pair_floor = fi if fi is not None else fj
                floor_walls = _walls_for_floor(walls, pair_floor)
                floor_rooms = _rooms_for_floor(rooms, pair_floor)
                if bool(
                    wall_collision(
                        mids[i],
                        mids[j],
                        floor_walls,
                        door_events=doors,
                        timestamp=timestamp,
                        door_grace_s=self.door_grace_s,
                        rooms=floor_rooms,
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
        room_floors = {
            str(r.get("area_id")): (str(r.get("floor_id")).strip() if r.get("floor_id") else None)
            for r in (rooms or ())
            if r.get("area_id")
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

            comp_floors = [lnk.floor_id for lnk in comp if lnk.floor_id is not None]
            cluster_floor = comp_floors[0] if comp_floors else None
            floor_rooms = _rooms_for_floor(rooms, cluster_floor)
            hx, hy = self._estimate_hotspot(
                comp, width_m, height_m, floor_rooms, radio_observations
            )
            area_id = find_area_for_point(
                hx, hy, floor_rooms, floor_id=cluster_floor
            )
            if cluster_floor is None and area_id is not None:
                cluster_floor = room_floors.get(area_id)
            clusters.append(
                _ObservationCluster(
                    links=comp,
                    hx=hx,
                    hy=hy,
                    area_id=area_id,
                    has_zigbee=any(lnk.kind == "zigbee" for lnk in comp),
                    has_csi=any(lnk.kind == "csi" for lnk in comp),
                    floor_id=cluster_floor,
                )
            )

        # Merge nearby clusters ONLY if on same floor and in same/adjacent rooms without blocking walls.
        merged = True
        while merged and len(clusters) > 1:
            merged = False
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    ca, cb = clusters[i], clusters[j]
                    if ca.floor_id is not None and cb.floor_id is not None and ca.floor_id != cb.floor_id:
                        continue
                    dist = math.hypot(ca.hx - cb.hx, ca.hy - cb.hy)
                    if dist >= self.min_target_separation_m:
                        continue
                    pair_floor = ca.floor_id if ca.floor_id is not None else cb.floor_id
                    floor_walls = _walls_for_floor(walls, pair_floor)
                    floor_rooms = _rooms_for_floor(rooms, pair_floor)
                    if bool(
                        wall_collision(
                            (ca.hx, ca.hy),
                            (cb.hx, cb.hy),
                            floor_walls,
                            door_events=doors,
                            timestamp=timestamp,
                            door_grace_s=self.door_grace_s,
                            rooms=floor_rooms,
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
                        combined_links, width_m, height_m, floor_rooms, radio_observations
                    )
                    area_id = find_area_for_point(
                        hx, hy, floor_rooms, floor_id=pair_floor
                    )
                    if pair_floor is None and area_id is not None:
                        pair_floor = room_floors.get(area_id)
                    clusters[i] = _ObservationCluster(
                        links=combined_links,
                        hx=hx,
                        hy=hy,
                        area_id=area_id,
                        has_zigbee=ca.has_zigbee or cb.has_zigbee,
                        has_csi=ca.has_csi or cb.has_csi,
                        floor_id=pair_floor,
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
        *,
        floor_id: str | None = None,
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
        area_id = find_area_for_point(x, y, rooms, floor_id=floor_id)
        return x, y, accuracy_m, area_id

    @staticmethod
    def _door_floors(
        door: DoorEvent,
        room_floors: Mapping[str, str | None],
    ) -> set[str]:
        floors: set[str] = set()
        if door.floor_id:
            floors.add(door.floor_id)
        for fid in door.floor_ids:
            if fid:
                floors.add(fid)
        for aid in door.area_ids:
            rf = room_floors.get(aid)
            if rf:
                floors.add(rf)
        return floors

    def _can_transition_floor(
        self,
        track: _TargetTrack,
        cluster: _ObservationCluster,
        *,
        stairs: Sequence[StairPortal],
        doors: Sequence[DoorEvent],
        room_floors: Mapping[str, str | None],
        timestamp: float,
    ) -> tuple[bool, StairPortal | None]:
        if (
            track.floor_id is None
            or cluster.floor_id is None
            or track.floor_id == cluster.floor_id
        ):
            return True, None

        for portal in stairs:
            if not portal.connects(track.floor_id, cluster.floor_id):
                continue
            d_track = math.hypot(track.x - portal.x, track.y - portal.y)
            d_cluster = math.hypot(cluster.hx - portal.x, cluster.hy - portal.y)
            near_portal = (
                d_track <= portal.radius_m
                or (
                    d_cluster <= portal.radius_m
                    and d_track <= portal.radius_m + 1.2
                )
            )
            if near_portal and d_cluster <= max(portal.radius_m * 1.8, portal.radius_m + 1.5):
                return True, portal

        for door in doors:
            if not door.is_passable(timestamp, self.door_grace_s):
                continue
            d_floors = self._door_floors(door, room_floors)
            if cluster.floor_id not in d_floors:
                continue
            if door.position is not None:
                d_track = math.hypot(
                    track.x - door.position[0], track.y - door.position[1]
                )
                d_cluster = math.hypot(
                    cluster.hx - door.position[0], cluster.hy - door.position[1]
                )
                if d_track > max(door.radius_m * 2.5, 2.5) and d_cluster > max(
                    door.radius_m * 2.5, 2.5
                ):
                    continue
            return True, None

        return False, None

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

    @staticmethod
    def _clean_link_sensor_id(link_id: str) -> str:
        sid = str(link_id or "").strip()
        for prefix in ("csi_node:", "csi_room:"):
            if sid.startswith(prefix):
                return sid[len(prefix) :].strip()
        return sid

    @staticmethod
    def _match_endpoint_node(
        point: tuple[float, float],
        link_floor: str | None,
        node_positions: Mapping[str, tuple[float, float]],
        node_floors: Mapping[str, str | None],
        *,
        max_dist_m: float = 0.5,
    ) -> str | None:
        best_nid: str | None = None
        best_dist = max_dist_m
        for nid, pos in sorted(node_positions.items()):
            nf = node_floors.get(nid)
            if nf is not None and link_floor is not None and nf != link_floor:
                continue
            d = math.hypot(pos[0] - point[0], pos[1] - point[1])
            if d <= best_dist:
                best_dist = d
                best_nid = nid
        return best_nid

    def _compute_track_sensors(
        self,
        *,
        x: float,
        y: float,
        floor_id: str | None,
        area_id: str | None,
        cluster_links: Sequence[RadioLink],
        active_links: Sequence[RadioLink],
        node_positions: Mapping[str, tuple[float, float]],
        node_floors: Mapping[str, str | None],
        plugs: Sequence[PlugState],
        doors: Sequence[DoorEvent],
        room_polygons: Mapping[str, Any],
        rooms: Sequence[Mapping[str, Any]] | None,
        breathing_by_area: Mapping[str, float] | None,
        timestamp: float,
        wasp_confirmed: bool,
    ) -> tuple[list[str], str | None]:
        """Compute contributing sensors (`detected_by`) and `primary_sensor` for a target."""
        scores: dict[str, float] = {}

        if cluster_links:
            starts = np.asarray([lnk.start for lnk in cluster_links], dtype=np.float64)
            ends = np.asarray([lnk.end for lnk in cluster_links], dtype=np.float64)
            pt = np.asarray([[float(x), float(y)]], dtype=np.float64)
            dists = point_to_segment_distance(pt, starts, ends)[0]
            closest_idx = int(np.argmin(dists))

            for idx, lnk in enumerate(cluster_links):
                d_seg = float(dists[idx])
                if idx != closest_idx and d_seg > 3.0:
                    continue
                sigma = 0.95 if lnk.kind == "zigbee" else 0.65
                link_contrib = max(1e-4, float(lnk.intensity)) * max(
                    1e-3, math.exp(-0.5 * (d_seg / sigma) ** 2)
                )
                if lnk.nodes:
                    mid_x = 0.5 * (lnk.start[0] + lnk.end[0])
                    mid_y = 0.5 * (lnk.start[1] + lnk.end[1])
                    for n_idx, raw_nid in enumerate(lnk.nodes):
                        nid = str(raw_nid).strip()
                        if not nid:
                            continue
                        if nid in node_positions:
                            nx, ny = node_positions[nid]
                        elif len(lnk.nodes) == 2 and n_idx == 0:
                            nx, ny = lnk.start
                        elif len(lnk.nodes) == 2 and n_idx == 1:
                            nx, ny = lnk.end
                        else:
                            nx, ny = mid_x, mid_y
                        d_node = math.hypot(x - nx, y - ny)
                        scores[nid] = scores.get(nid, 0.0) + link_contrib / (0.25 + d_node)
                else:
                    matched_endpoints: list[tuple[str, tuple[float, float]]] = []
                    seen_ep: set[str] = set()
                    for ep in (lnk.start, lnk.end):
                        ep_nid = self._match_endpoint_node(
                            ep, lnk.floor_id, node_positions, node_floors
                        )
                        if ep_nid and ep_nid not in seen_ep:
                            seen_ep.add(ep_nid)
                            matched_endpoints.append((ep_nid, node_positions[ep_nid]))
                    if matched_endpoints:
                        for ep_nid, (nx, ny) in matched_endpoints:
                            d_node = math.hypot(x - nx, y - ny)
                            scores[ep_nid] = scores.get(ep_nid, 0.0) + link_contrib / (
                                0.25 + d_node
                            )
                    else:
                        sid = self._clean_link_sensor_id(lnk.link_id)
                        if sid:
                            scores[sid] = scores.get(sid, 0.0) + link_contrib

        if wasp_confirmed and area_id:
            for plug in plugs:
                if plug.area_id != area_id:
                    continue
                thr = (
                    plug.threshold_w
                    if plug.threshold_w is not None
                    else self.plug_power_threshold_w
                )
                if plug.power_w <= thr:
                    continue
                safe_thr = max(1.0, float(thr))
                base = 1.5 + min(3.0, float(plug.power_w) / safe_thr)
                if plug.position is not None:
                    d_plug = math.hypot(x - plug.position[0], y - plug.position[1])
                    base /= 0.25 + d_plug
                scores[plug.entity_id] = scores.get(plug.entity_id, 0.0) + base

            floor_rooms = _rooms_for_floor(rooms, floor_id)
            breathing = self._area_breathing_energy(
                area_id, breathing_by_area, active_links, floor_rooms
            )
            if breathing >= self.breathing_threshold:
                attributed_from_links = False
                for lnk in active_links:
                    if lnk.breathing_energy < self.breathing_threshold:
                        continue
                    mid_x = 0.5 * (lnk.start[0] + lnk.end[0])
                    mid_y = 0.5 * (lnk.start[1] + lnk.end[1])
                    if find_area_for_point(mid_x, mid_y, floor_rooms) != area_id:
                        continue
                    b_score = 1.5 + float(lnk.breathing_energy) * 10.0
                    if lnk.nodes:
                        for raw_nid in lnk.nodes:
                            nid = str(raw_nid).strip()
                            if nid:
                                scores[nid] = scores.get(nid, 0.0) + b_score
                                attributed_from_links = True
                    else:
                        sid = self._clean_link_sensor_id(lnk.link_id)
                        if sid:
                            scores[sid] = scores.get(sid, 0.0) + b_score
                            attributed_from_links = True

                if not attributed_from_links:
                    poly = room_polygons.get(area_id)
                    room_nodes: list[tuple[str, tuple[float, float]]] = []
                    if poly and node_positions:
                        cand_ids: list[str] = []
                        cand_pts: list[tuple[float, float]] = []
                        for nid, pos in sorted(node_positions.items()):
                            nf = node_floors.get(nid)
                            if nf is not None and floor_id is not None and nf != floor_id:
                                continue
                            cand_ids.append(nid)
                            cand_pts.append(pos)
                        if cand_pts:
                            inside_mask = points_in_polygon(
                                np.asarray(cand_pts, dtype=np.float64), poly
                            )
                            for idx, is_in in enumerate(inside_mask):
                                if bool(is_in):
                                    room_nodes.append((cand_ids[idx], cand_pts[idx]))
                    b_score = 1.5 + float(breathing) * 10.0
                    if room_nodes:
                        for nid, (nx, ny) in room_nodes:
                            d_node = math.hypot(x - nx, y - ny)
                            scores[nid] = scores.get(nid, 0.0) + b_score / (0.25 + d_node)
                    else:
                        b_sid = f"csi_breathing:{area_id}"
                        scores[b_sid] = scores.get(b_sid, 0.0) + b_score

            for door in self._doors_for_area(area_id, doors, room_polygons):
                if not door.is_passable(timestamp, self.door_grace_s):
                    scores[door.door_id] = scores.get(door.door_id, 0.0) + 0.4
        elif not cluster_links and area_id:
            for door in self._doors_for_area(area_id, doors, room_polygons):
                if door.is_passable(timestamp, self.door_grace_s):
                    scores[door.door_id] = scores.get(door.door_id, 0.0) + 0.6

        if not scores:
            return [], None

        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        detected_by = [sid for sid, _ in ranked]
        return detected_by, detected_by[0]

    def _spawn_track(
        self,
        cluster: _ObservationCluster,
        *,
        width_m: float,
        height_m: float,
        rooms: Sequence[Mapping[str, Any]] | None,
        room_polygons: Mapping[str, Any],
        radio_observations: Mapping[str, Any] | None,
        floor_elevations: Mapping[str, float],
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

        floor_rooms = _rooms_for_floor(rooms, cluster.floor_id)
        likelihood = compute_rti_likelihood(particles, cluster.links) * compute_fingerprint_likelihood(
            particles, floor_rooms, radio_observations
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

        x, y, accuracy_m, area_id = self._summarize_particles(
            particles, weights, floor_rooms, floor_id=cluster.floor_id
        )
        trail: deque[tuple[float, float, float]] = deque()
        self._trim_and_append_trail(trail, timestamp, x, y)
        track_floor = cluster.floor_id
        track_z = (
            round(float(floor_elevations.get(track_floor, 0.0)), 3)
            if track_floor
            else 0.0
        )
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
            z=track_z,
            floor_id=track_floor,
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
        floors: Sequence[Mapping[str, Any]] | None = None,
        stairs: Sequence[Any] | None = None,
        all_residents_away: bool = False,
        timestamp: float | None = None,
    ) -> list[dict[str, Any]]:
        """Advance the particle filter by one step and return target JSON dicts."""
        ts = float(time.time() if timestamp is None else timestamp)
        positions = _normalize_node_positions(node_positions)
        node_floors = _normalize_node_floors(node_positions)
        walls = _normalize_walls(inferred_walls)
        doors = _normalize_doors(door_events)
        plugs = _normalize_plugs(power_plugs)
        stair_portals = _normalize_stairs(stairs)
        active_links = detect_active_rti_links(
            radio_links=radio_links,
            csi_links=csi_links,
            zigbee_links=zigbee_links,
            node_positions=node_positions,
        )
        if all_residents_away:
            active_links = [
                lnk for lnk in active_links if float(lnk.intensity) >= 0.8
            ]
        width_m, height_m = _resolve_bounds(bounds, rooms, active_links)
        room_polygons = {
            str(r.get("area_id")): r.get("polygon")
            for r in (rooms or ())
            if r.get("area_id") and r.get("polygon")
        }
        room_floors = {
            str(r.get("area_id")): (str(r.get("floor_id")).strip() if r.get("floor_id") else None)
            for r in (rooms or ())
            if r.get("area_id")
        }
        floor_elevations: dict[str, float] = {}
        for r in (rooms or ()):
            if isinstance(r, Mapping) and r.get("floor_id") and "z" in r and r["z"] is not None:
                try:
                    floor_elevations[str(r["floor_id"]).strip()] = float(r["z"])
                except (TypeError, ValueError):
                    pass
        for fl in (floors or ()):
            if isinstance(fl, Mapping) and fl.get("floor_id"):
                fid = str(fl["floor_id"]).strip()
                try:
                    level = int(fl.get("level", 0))
                except (TypeError, ValueError):
                    level = 0
                try:
                    elev = float(fl.get("elevation_m", float(level) * 2.7))
                except (TypeError, ValueError):
                    elev = float(level) * 2.7
                floor_elevations[fid] = elev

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

        # 1. Greedy nearest-neighbor data association gated by floor transitions and wall_collision.
        candidate_pairs: list[tuple[float, str, int]] = []
        transition_portals: dict[tuple[str, int], StairPortal | None] = {}
        for tid, track in self._tracks.items():
            for c_idx, cluster in enumerate(clusters):
                dist = math.hypot(track.x - cluster.hx, track.y - cluster.hy)
                if dist > self.max_association_distance_m:
                    continue

                if (
                    track.floor_id is not None
                    and cluster.floor_id is not None
                    and track.floor_id != cluster.floor_id
                ):
                    allowed, portal = self._can_transition_floor(
                        track,
                        cluster,
                        stairs=stair_portals,
                        doors=doors,
                        room_floors=room_floors,
                        timestamp=ts,
                    )
                    if not allowed:
                        continue
                    transition_portals[(tid, c_idx)] = portal
                    # On floor change via stair/door, check wall collision on target floor from portal.
                    origin_xy = (
                        (portal.x, portal.y) if portal is not None else (track.x, track.y)
                    )
                    target_walls = _walls_for_floor(walls, cluster.floor_id)
                    target_rooms = _rooms_for_floor(rooms, cluster.floor_id)
                else:
                    origin_xy = (track.x, track.y)
                    active_floor = (
                        track.floor_id if track.floor_id is not None else cluster.floor_id
                    )
                    target_walls = _walls_for_floor(walls, active_floor)
                    target_rooms = _rooms_for_floor(rooms, active_floor)

                if bool(
                    wall_collision(
                        origin_xy,
                        (cluster.hx, cluster.hy),
                        target_walls,
                        door_events=doors,
                        timestamp=ts,
                        door_grace_s=self.door_grace_s,
                        rooms=target_rooms,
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
                c_idx = matched_tracks[tid]
                cluster = clusters[c_idx]
                floor_changed = (
                    track.floor_id is not None
                    and cluster.floor_id is not None
                    and track.floor_id != cluster.floor_id
                )
                if floor_changed:
                    track.floor_id = cluster.floor_id
                    track.z = (
                        round(float(floor_elevations.get(track.floor_id, 0.0)), 3)
                        if track.floor_id
                        else 0.0
                    )
                    portal = transition_portals.get((tid, c_idx))
                    anchor_x = portal.x if portal is not None else cluster.hx
                    anchor_y = portal.y if portal is not None else cluster.hy
                    n = len(track.particles)
                    track.particles = np.column_stack(
                        (
                            np.clip(self._rng.normal(anchor_x, 0.35, size=n), 0.0, width_m),
                            np.clip(self._rng.normal(anchor_y, 0.35, size=n), 0.0, height_m),
                        )
                    )
                    track.weights = np.full(n, 1.0 / n, dtype=np.float64)
                elif track.floor_id is None and cluster.floor_id is not None:
                    track.floor_id = cluster.floor_id
                    track.z = round(float(floor_elevations.get(track.floor_id, 0.0)), 3)

                active_floor = track.floor_id
                floor_walls = _walls_for_floor(walls, active_floor)
                floor_rooms = _rooms_for_floor(rooms, active_floor)
                sigma = max(0.45, 1.5 * max(dt, 0.2))
                track.particles = self._apply_bounded_motion(
                    track.particles,
                    sigma_m=sigma,
                    width_m=width_m,
                    height_m=height_m,
                    walls=floor_walls,
                    doors=doors,
                    timestamp=ts,
                    rooms=floor_rooms,
                    explore_fraction=0.15,
                )
                likelihood = compute_rti_likelihood(
                    track.particles, cluster.links
                ) * compute_fingerprint_likelihood(
                    track.particles, floor_rooms, radio_observations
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
                    track.particles, track.weights, floor_rooms, floor_id=active_floor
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
                track.detected_by, track.primary_sensor = self._compute_track_sensors(
                    x=nx,
                    y=ny,
                    floor_id=track.floor_id,
                    area_id=track.area_id,
                    cluster_links=cluster.links,
                    active_links=active_links,
                    node_positions=positions,
                    node_floors=node_floors,
                    plugs=plugs,
                    doors=doors,
                    room_polygons=room_polygons,
                    rooms=rooms,
                    breathing_by_area=breathing_by_area,
                    timestamp=ts,
                    wasp_confirmed=False,
                )
            else:
                area_id = track.area_id
                active_floor = track.floor_id
                floor_walls = _walls_for_floor(walls, active_floor)
                floor_rooms = _rooms_for_floor(rooms, active_floor)
                area_doors = self._doors_for_area(area_id, doors, room_polygons)
                door_passable = any(
                    d.is_passable(ts, self.door_grace_s) for d in area_doors
                )
                breathing = self._area_breathing_energy(
                    area_id, breathing_by_area, active_links, floor_rooms
                )
                active_plug = self._has_active_plug(area_id, plugs)
                wasp_confirmed = (
                    not all_residents_away
                    and area_id is not None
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
                        walls=floor_walls,
                        doors=doors,
                        timestamp=ts,
                        rooms=floor_rooms,
                        explore_fraction=0.0,
                        restrict_polygon=restrict_poly,
                    )
                    likelihood = compute_fingerprint_likelihood(
                        track.particles, floor_rooms, radio_observations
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
                        track.particles, track.weights, floor_rooms, floor_id=active_floor
                    )
                    track.x, track.y = nx, ny
                    track.accuracy_m = accuracy_m
                    track.area_id = resolved_area or area_id
                    track.ema_speed_mps = 0.0
                    track.state = "static"
                    track.last_update_ts = ts
                    track.last_active_ts = ts
                    self._trim_and_append_trail(track.trail, ts, nx, ny)
                    track.detected_by, track.primary_sensor = self._compute_track_sensors(
                        x=nx,
                        y=ny,
                        floor_id=track.floor_id,
                        area_id=track.area_id,
                        cluster_links=(),
                        active_links=active_links,
                        node_positions=positions,
                        node_floors=node_floors,
                        plugs=plugs,
                        doors=doors,
                        room_polygons=room_polygons,
                        rooms=rooms,
                        breathing_by_area=breathing_by_area,
                        timestamp=ts,
                        wasp_confirmed=True,
                    )
                else:
                    if (
                        self.inactivity_timeout_s <= 0.0
                        or (ts - track.last_active_ts) > self.inactivity_timeout_s
                    ):
                        expired_track_ids.append(tid)
                        continue
                    track.particles = self._apply_bounded_motion(
                        track.particles,
                        sigma_m=0.06,
                        width_m=width_m,
                        height_m=height_m,
                        walls=floor_walls,
                        doors=doors,
                        timestamp=ts,
                        rooms=floor_rooms,
                        explore_fraction=0.0,
                    )
                    nx, ny, accuracy_m, resolved_area = self._summarize_particles(
                        track.particles, track.weights, floor_rooms, floor_id=active_floor
                    )
                    track.x, track.y = nx, ny
                    track.accuracy_m = accuracy_m
                    track.area_id = resolved_area
                    track.ema_speed_mps *= 0.5
                    if track.ema_speed_mps < self.moving_speed_threshold_mps:
                        track.state = "static"
                    track.last_update_ts = ts
                    self._trim_and_append_trail(track.trail, ts, nx, ny)
                    track.detected_by, track.primary_sensor = self._compute_track_sensors(
                        x=nx,
                        y=ny,
                        floor_id=track.floor_id,
                        area_id=track.area_id,
                        cluster_links=(),
                        active_links=active_links,
                        node_positions=positions,
                        node_floors=node_floors,
                        plugs=plugs,
                        doors=doors,
                        room_polygons=room_polygons,
                        rooms=rooms,
                        breathing_by_area=breathing_by_area,
                        timestamp=ts,
                        wasp_confirmed=False,
                    )

        for tid in expired_track_ids:
            self._tracks.pop(tid, None)

        # 3. Unmatched clusters: spawn new targets or reject isolated CSI / inter-slab bleed.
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

            # Reject cross-floor vertical bleed directly above/below an existing track
            # when no stair portal or open floor door supports a new occupant there.
            if cluster.floor_id is not None and active_plug is None:
                blocked_by_bleed = False
                for existing in self._tracks.values():
                    if existing.floor_id is None or existing.floor_id == cluster.floor_id:
                        continue
                    if (
                        math.hypot(existing.x - cluster.hx, existing.y - cluster.hy)
                        < self.min_target_separation_m
                    ):
                        allowed, _ = self._can_transition_floor(
                            existing,
                            cluster,
                            stairs=stair_portals,
                            doors=doors,
                            room_floors=room_floors,
                            timestamp=ts,
                        )
                        if not allowed:
                            blocked_by_bleed = True
                            break
                if blocked_by_bleed:
                    continue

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
                floor_elevations=floor_elevations,
                timestamp=ts,
            )
            new_track.detected_by, new_track.primary_sensor = self._compute_track_sensors(
                x=new_track.x,
                y=new_track.y,
                floor_id=new_track.floor_id,
                area_id=new_track.area_id,
                cluster_links=cluster.links,
                active_links=active_links,
                node_positions=positions,
                node_floors=node_floors,
                plugs=plugs,
                doors=doors,
                room_polygons=room_polygons,
                rooms=rooms,
                breathing_by_area=breathing_by_area,
                timestamp=ts,
                wasp_confirmed=False,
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

        multifloor_active = bool(
            floors is not None
            or stairs is not None
            or any(
                isinstance(r, Mapping) and (r.get("floor_id") is not None or "z" in r)
                for r in (rooms or ())
            )
            or any(lnk.floor_id is not None for lnk in active_links)
            or any(t.floor_id is not None for t in self._tracks.values())
        )

        output: list[dict[str, Any]] = []
        for track in (self._tracks[tid] for tid in self.target_ids):
            entry: dict[str, Any] = {
                "id": track.target_id,
                "x": round(track.x, 3),
                "y": round(track.y, 3),
                "accuracy_m": round(track.accuracy_m, 3),
                "state": track.state,
                "area_id": track.area_id,
                "trail": [[round(tx, 3), round(ty, 3)] for _, tx, ty in track.trail],
                "detected_by": list(track.detected_by),
                "primary_sensor": track.primary_sensor,
            }
            if multifloor_active:
                entry["floor_id"] = track.floor_id
                entry["z"] = round(track.z, 3)
            output.append(entry)
        return output
