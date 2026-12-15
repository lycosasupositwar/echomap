"""2D spatial reconstruction (classical MDS) and wall inference for EchoMap."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Iterable, Mapping, Sequence

import numpy as np


@dataclass(frozen=True, slots=True)
class RadioPropagationModel:
    """Log-distance radio propagation model converting LQI to path loss / distance."""

    d0_m: float = 1.0
    pl0_db: float = 40.0
    path_loss_exponent: float = 2.4
    pl_min_db: float = 35.0
    pl_max_db: float = 95.0
    min_distance_m: float = 0.2
    max_distance_m: float = 40.0
    slab_attenuation_db: float = 18.0

    def expected_path_loss_db(self, distance_m: float) -> float:
        """Return free-space/log-distance expected path loss (dB) at distance_m."""
        d_eff = max(float(distance_m), self.min_distance_m)
        return self.pl0_db + 10.0 * self.path_loss_exponent * math.log10(
            d_eff / self.d0_m
        )

    def lqi_to_path_loss_db(self, lqi: float) -> float:
        """Map Zigbee LQI in [0, 255] linearly to estimated path loss in dB."""
        clamped = min(255.0, max(0.0, float(lqi)))
        return self.pl_max_db - (clamped / 255.0) * (self.pl_max_db - self.pl_min_db)

    def lqi_to_distance_m(self, lqi: float, *, floors_crossed: int = 0) -> float:
        """Convert Zigbee LQI to a clamped 3D pseudo-distance in meters."""
        pl_db = (
            self.lqi_to_path_loss_db(lqi)
            - abs(int(floors_crossed)) * self.slab_attenuation_db
        )
        exponent = (pl_db - self.pl0_db) / (10.0 * self.path_loss_exponent)
        dist = self.d0_m * (10.0**exponent)
        return min(self.max_distance_m, max(self.min_distance_m, dist))


def normalize_floors(
    floors: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Normalize floor definitions with integer level and default elevation_m = level * 2.7."""
    if not floors:
        return []
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in floors:
        if not isinstance(raw, Mapping):
            continue
        floor_id = str(raw.get("floor_id") or raw.get("id") or "").strip()
        if not floor_id or floor_id in seen_ids:
            continue
        seen_ids.add(floor_id)
        name = str(raw.get("name") or floor_id).strip() or floor_id
        try:
            level = int(raw.get("level", 0))
        except (TypeError, ValueError):
            level = 0
        elev_val: float | None = None
        if raw.get("elevation_m") is not None:
            try:
                parsed = float(raw["elevation_m"])
                if math.isfinite(parsed):
                    elev_val = parsed
            except (TypeError, ValueError):
                elev_val = None
        if elev_val is None:
            elev_val = float(level) * 2.7
        normalized.append(
            {
                "floor_id": floor_id,
                "name": name,
                "level": level,
                "elevation_m": round(elev_val, 3),
            }
        )
    normalized.sort(key=lambda item: (item["level"], item["floor_id"]))
    return normalized


def resolve_node_floors(
    node_ids: Iterable[str],
    ha_node_floors: Mapping[str, str | None] | None = None,
    node_floor_overrides: Mapping[str, str | None] | None = None,
) -> dict[str, str | None]:
    """Resolve node floor_id using priority: node_floor_overrides > HA floor_id > None."""
    resolved: dict[str, str | None] = {}
    ha_map = ha_node_floors or {}
    override_map = node_floor_overrides or {}
    for raw_nid in node_ids:
        nid = str(raw_nid or "").strip()
        if not nid:
            continue
        raw_override = override_map.get(nid)
        if raw_override is not None and str(raw_override).strip():
            resolved[nid] = str(raw_override).strip()
            continue
        raw_ha = ha_map.get(nid)
        if raw_ha is not None and str(raw_ha).strip():
            resolved[nid] = str(raw_ha).strip()
            continue
        resolved[nid] = None
    return resolved


def project_horizontal_distance(distance_3d_m: float, delta_z_m: float) -> float:
    """Project a 3D Euclidean distance onto the horizontal XY plane."""
    d3 = float(distance_3d_m)
    dz = float(delta_z_m)
    return math.sqrt(max(d3 * d3 - dz * dz, 0.0))


def _normalize_pairwise_map(
    raw_map: Mapping[tuple[str, str], float] | None,
    *,
    positive_only: bool = False,
) -> dict[tuple[str, str], float]:
    """Symmetrize unordered node pairs by averaging reciprocal entries."""
    if not raw_map:
        return {}

    grouped: dict[tuple[str, str], list[float]] = {}
    for pair, raw_val in raw_map.items():
        if not isinstance(pair, tuple) or len(pair) != 2:
            continue
        a, b = str(pair[0]), str(pair[1])
        if not a or not b or a == b:
            continue
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(val):
            continue
        if positive_only and val <= 0.0:
            continue

        key = (a, b) if a < b else (b, a)
        grouped.setdefault(key, []).append(val)

    return {key: sum(vals) / len(vals) for key, vals in grouped.items()}


def _collect_node_ids(
    ftm_pairs: Mapping[tuple[str, str], float],
    lqi_pairs: Mapping[tuple[str, str], float],
    node_ids: Iterable[str] | None,
) -> list[str]:
    """Collect sorted unique node identifiers across inputs."""
    nodes: set[str] = set()
    if node_ids is not None:
        nodes.update(str(nid) for nid in node_ids if str(nid))
    for a, b in ftm_pairs:
        nodes.add(a)
        nodes.add(b)
    for a, b in lqi_pairs:
        nodes.add(a)
        nodes.add(b)
    return sorted(nodes)


def align_positions_procrustes(
    positions: Mapping[str, tuple[float, float]],
    reference_positions: Mapping[str, tuple[float, float]] | None,
    *,
    allow_reflection: bool = True,
) -> dict[str, tuple[float, float]]:
    """Align 2D node positions onto previous reference coordinates via Procrustes."""
    if not positions or not reference_positions:
        return dict(positions)

    common = sorted(nid for nid in positions if nid in reference_positions)
    if len(common) < 2:
        return dict(positions)

    p_common = np.array([positions[nid] for nid in common], dtype=np.float64)
    q_common = np.array([reference_positions[nid] for nid in common], dtype=np.float64)

    p_mean = p_common.mean(axis=0)
    q_mean = q_common.mean(axis=0)
    p_centered = p_common - p_mean
    q_centered = q_common - q_mean

    if float(np.linalg.norm(p_centered)) < 1e-12 or float(np.linalg.norm(q_centered)) < 1e-12:
        return dict(positions)

    cov = p_centered.T @ q_centered
    u_mat, _, vt_mat = np.linalg.svd(cov)
    rot = u_mat @ vt_mat
    if not allow_reflection and float(np.linalg.det(rot)) < 0.0:
        u_adj = u_mat.copy()
        u_adj[:, -1] *= -1.0
        rot = u_adj @ vt_mat

    ordered_ids = sorted(positions.keys())
    all_pts = np.array([positions[nid] for nid in ordered_ids], dtype=np.float64)
    aligned = (all_pts - p_mean) @ rot + q_mean

    min_vals = aligned.min(axis=0)
    if np.any(min_vals < -1e-9):
        aligned = aligned - np.minimum(min_vals, 0.0)
    aligned = np.where(np.abs(aligned) < 1e-12, 0.0, aligned)

    return {
        nid: (float(aligned[idx, 0]), float(aligned[idx, 1]))
        for idx, nid in enumerate(ordered_ids)
    }


def solve_node_positions(
    ftm_distances: Mapping[tuple[str, str], float] | None = None,
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    node_ids: Iterable[str] | None = None,
    model: RadioPropagationModel | None = None,
    previous_positions: Mapping[str, tuple[float, float]] | None = None,
    floors: Iterable[Mapping[str, Any]] | None = None,
    node_floors: Mapping[str, str | None] | None = None,
    node_floor_overrides: Mapping[str, str | None] | None = None,
) -> dict[str, tuple[float, float]]:
    """Compute 2D (x, y) coordinates of fixed nodes using constrained 2.5D/3D MDS.

    FTM distances (in meters) override Zigbee LQI pseudo-distances when both are
    present. For inter-floor links, slab attenuation (abs(level_a - level_b) *
    slab_attenuation_db) is subtracted before projecting the 3D distance onto the
    horizontal XY plane so stacked floors align automatically.
    """
    radio_model = model or RadioPropagationModel()
    ftm_pairs = _normalize_pairwise_map(ftm_distances, positive_only=True)
    lqi_pairs = _normalize_pairwise_map(lqi_matrix, positive_only=False)
    extra_ids: set[str] = set(str(nid) for nid in (node_ids or ()) if str(nid))
    if node_floors:
        extra_ids.update(str(nid) for nid in node_floors if str(nid))
    if node_floor_overrides:
        extra_ids.update(str(nid) for nid in node_floor_overrides if str(nid))
    nodes = _collect_node_ids(ftm_pairs, lqi_pairs, extra_ids or None)

    n = len(nodes)
    if n == 0:
        return {}
    if n == 1:
        return {nodes[0]: (0.0, 0.0)}

    normalized_floors = normalize_floors(floors)
    level_by_floor = {f["floor_id"]: int(f["level"]) for f in normalized_floors}
    elev_by_floor = {f["floor_id"]: float(f["elevation_m"]) for f in normalized_floors}
    resolved_floors = resolve_node_floors(
        nodes,
        ha_node_floors=node_floors,
        node_floor_overrides=node_floor_overrides,
    )

    def _interfloor_params(a: str, b: str) -> tuple[int, float]:
        fa = resolved_floors.get(a)
        fb = resolved_floors.get(b)
        if fa and fb and fa in level_by_floor and fb in level_by_floor:
            return abs(level_by_floor[fa] - level_by_floor[fb]), (
                elev_by_floor[fa] - elev_by_floor[fb]
            )
        return 0, 0.0

    index_by_id = {nid: idx for idx, nid in enumerate(nodes)}
    dist = np.full((n, n), np.inf, dtype=np.float64)
    np.fill_diagonal(dist, 0.0)

    # Populate LQI pseudo-distances first, then let FTM override where measured.
    for (a, b), lqi in lqi_pairs.items():
        i, j = index_by_id[a], index_by_id[b]
        levels_crossed, dz = _interfloor_params(a, b)
        if levels_crossed >= 1 and float(lqi) <= 0.0:
            continue
        d_3d = radio_model.lqi_to_distance_m(lqi, floors_crossed=levels_crossed)
        d_xy = (
            project_horizontal_distance(d_3d, dz)
            if levels_crossed >= 1
            else d_3d
        )
        dist[i, j] = d_xy
        dist[j, i] = d_xy

    for (a, b), d_ftm in ftm_pairs.items():
        i, j = index_by_id[a], index_by_id[b]
        levels_crossed, dz = _interfloor_params(a, b)
        d_xy = (
            project_horizontal_distance(d_ftm, dz)
            if levels_crossed >= 1
            else d_ftm
        )
        dist[i, j] = d_xy
        dist[j, i] = d_xy

    if n == 2:
        d_01 = float(dist[0, 1])
        if not math.isfinite(d_01):
            d_01 = 2.0
        return {nodes[0]: (0.0, 0.0), nodes[1]: (d_01, 0.0)}

    # Complete missing links in partial graphs with Floyd-Warshall shortest paths.
    for k in range(n):
        dist = np.minimum(dist, dist[:, [k]] + dist[[k], :])

    # Fallback for disconnected components so MDS remains well-defined.
    inf_mask = np.isinf(dist)
    if np.any(inf_mask):
        off_diag = ~np.eye(n, dtype=bool)
        finite_off_diag = dist[off_diag & ~inf_mask]
        fallback_dist = (
            1.5 * float(np.median(finite_off_diag))
            if finite_off_diag.size > 0
            else 2.0
        )
        dist = np.where(inf_mask, fallback_dist, dist)

    # Classical MDS (Torgerson double centering + eigen-decomposition).
    d2 = dist**2
    centering = np.eye(n, dtype=np.float64) - np.full((n, n), 1.0 / n, dtype=np.float64)
    b_mat = -0.5 * (centering @ d2 @ centering)
    b_mat = 0.5 * (b_mat + b_mat.T)

    eigvals, eigvecs = np.linalg.eigh(b_mat)
    top_idx = np.argsort(eigvals)[::-1][:2]
    top_vals = np.maximum(eigvals[top_idx], 0.0)
    coords = eigvecs[:, top_idx] * np.sqrt(top_vals)

    # Stabilize eigenvector sign deterministically.
    for col in range(coords.shape[1]):
        for val in coords[:, col]:
            if abs(val) > 1e-9:
                if val < 0.0:
                    coords[:, col] *= -1.0
                break

    coords = coords - coords.min(axis=0)
    coords = np.where(np.abs(coords) < 1e-12, 0.0, coords)

    positions = {
        nid: (float(coords[idx, 0]), float(coords[idx, 1]))
        for idx, nid in enumerate(nodes)
    }
    if previous_positions is not None:
        positions = align_positions_procrustes(positions, previous_positions)
    return positions


@dataclass(frozen=True, slots=True)
class InferredWall:
    """Inferred wall segment between two nearby nodes with excess attenuation."""

    start: tuple[float, float]
    end: tuple[float, float]
    attenuation_db: float
    wall_type: str
    node_pair: tuple[str, str]
    floor_id: str | None = None
    z: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize wall segment in the roadmap WebSocket/JSON schema."""
        data: dict[str, Any] = {
            "from": [round(self.start[0], 3), round(self.start[1], 3)],
            "to": [round(self.end[0], 3), round(self.end[1], 3)],
            "attenuation_db": round(self.attenuation_db, 2),
            "type": self.wall_type,
        }
        if self.floor_id is not None or self.z is not None:
            data["floor_id"] = self.floor_id
            data["z"] = round(float(self.z or 0.0), 3)
        return data


def infer_walls(
    positions: Mapping[str, tuple[float, float]],
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    model: RadioPropagationModel | None = None,
    max_pair_distance_m: float = 6.0,
    partition_threshold_db: float = 6.0,
    load_bearing_threshold_db: float = 12.0,
    wall_segment_length_m: float = 1.6,
    resolved_node_floors: Mapping[str, str | None] | None = None,
    floor_elevations: Mapping[str, float] | None = None,
    include_3d_fields: bool = False,
) -> list[InferredWall]:
    """Infer wall segments for nearby intra-floor node pairs exhibiting excess path loss."""
    radio_model = model or RadioPropagationModel()
    lqi_pairs = _normalize_pairwise_map(lqi_matrix, positive_only=False)
    half_len = max(0.1, float(wall_segment_length_m) / 2.0)

    walls: list[InferredWall] = []
    for (a, b), lqi in sorted(lqi_pairs.items()):
        if a not in positions or b not in positions:
            continue
        fa = resolved_node_floors.get(a) if resolved_node_floors is not None else None
        fb = resolved_node_floors.get(b) if resolved_node_floors is not None else None
        if resolved_node_floors is not None and fa != fb:
            continue

        xa, ya = positions[a]
        xb, yb = positions[b]
        dx = xb - xa
        dy = yb - ya
        d_geom = math.hypot(dx, dy)
        if d_geom <= 1e-6 or d_geom > max_pair_distance_m:
            continue

        observed_pl = radio_model.lqi_to_path_loss_db(lqi)
        expected_pl = radio_model.expected_path_loss_db(d_geom)
        excess_db = observed_pl - expected_pl
        if excess_db < partition_threshold_db:
            continue

        wall_type = (
            "load_bearing"
            if excess_db >= load_bearing_threshold_db
            else "partition"
        )
        mid_x = (xa + xb) / 2.0
        mid_y = (ya + yb) / 2.0
        # Unit normal perpendicular to the node-pair segment.
        nx = -dy / d_geom
        ny = dx / d_geom

        wall_floor = fa if include_3d_fields else None
        wall_z: float | None = None
        if include_3d_fields:
            wall_z = (
                round(float((floor_elevations or {}).get(fa, 0.0)), 3)
                if fa is not None
                else 0.0
            )

        walls.append(
            InferredWall(
                start=(mid_x - half_len * nx, mid_y - half_len * ny),
                end=(mid_x + half_len * nx, mid_y + half_len * ny),
                attenuation_db=excess_db,
                wall_type=wall_type,
                node_pair=(a, b),
                floor_id=wall_floor,
                z=wall_z,
            )
        )

    return walls


@dataclass(frozen=True, slots=True)
class SpatialMapResult:
    """Reconstructed 2D/3D floorplan topology compatible with roadmap JSON schema."""

    bounds: dict[str, float]
    nodes: list[dict[str, Any]]
    inferred_walls: list[InferredWall]
    floors: list[dict[str, Any]] | None = None
    stairs: list[dict[str, Any]] | None = None
    node_floor_overrides: dict[str, str] | None = None
    unassigned_nodes: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable map payload."""
        data: dict[str, Any] = {
            "bounds": dict(self.bounds),
            "nodes": [dict(node) for node in self.nodes],
            "inferred_walls": [wall.to_dict() for wall in self.inferred_walls],
        }
        if self.floors is not None:
            data["floors"] = [dict(floor) for floor in self.floors]
        if self.stairs is not None:
            data["stairs"] = [dict(stair) for stair in self.stairs]
        if self.node_floor_overrides is not None:
            data["node_floor_overrides"] = dict(self.node_floor_overrides)
        if self.unassigned_nodes is not None:
            data["unassigned_nodes"] = list(self.unassigned_nodes)
        return data

    def to_json(self) -> str:
        """Serialize map payload to a JSON string."""
        return json.dumps(self.to_dict())


def build_spatial_map(
    ftm_distances: Mapping[tuple[str, str], float] | None = None,
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    node_ids: Iterable[str] | None = None,
    model: RadioPropagationModel | None = None,
    previous_positions: Mapping[str, tuple[float, float]] | None = None,
    max_wall_pair_distance_m: float = 6.0,
    partition_threshold_db: float = 6.0,
    load_bearing_threshold_db: float = 12.0,
    floors: Iterable[Mapping[str, Any]] | None = None,
    node_floors: Mapping[str, str | None] | None = None,
    node_floor_overrides: Mapping[str, str | None] | None = None,
    stairs: Iterable[Mapping[str, Any]] | None = None,
) -> SpatialMapResult:
    """Run 2.5D/3D MDS projection and wall inference to produce a SpatialMapResult."""
    radio_model = model or RadioPropagationModel()
    multifloor_active = (
        floors is not None
        or node_floors is not None
        or node_floor_overrides is not None
        or stairs is not None
    )

    positions = solve_node_positions(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        node_ids=node_ids,
        model=radio_model,
        previous_positions=previous_positions,
        floors=floors,
        node_floors=node_floors,
        node_floor_overrides=node_floor_overrides,
    )

    normalized_floors = normalize_floors(floors) if multifloor_active else []
    elev_by_floor = {
        f["floor_id"]: float(f["elevation_m"]) for f in normalized_floors
    }
    resolved_floors = (
        resolve_node_floors(
            positions.keys(),
            ha_node_floors=node_floors,
            node_floor_overrides=node_floor_overrides,
        )
        if multifloor_active
        else {}
    )

    walls = infer_walls(
        positions,
        lqi_matrix=lqi_matrix,
        model=radio_model,
        max_pair_distance_m=max_wall_pair_distance_m,
        partition_threshold_db=partition_threshold_db,
        load_bearing_threshold_db=load_bearing_threshold_db,
        resolved_node_floors=resolved_floors if multifloor_active else None,
        floor_elevations=elev_by_floor if multifloor_active else None,
        include_3d_fields=multifloor_active,
    )

    if positions:
        xs = [pos[0] for pos in positions.values()]
        ys = [pos[1] for pos in positions.values()]
        width_m = round(max(xs) - min(xs), 3)
        height_m = round(max(ys) - min(ys), 3)
    else:
        width_m = 0.0
        height_m = 0.0

    if multifloor_active:
        ha_map = node_floors or {}
        clean_overrides = {
            str(k).strip(): str(v).strip()
            for k, v in (node_floor_overrides or {}).items()
            if str(k).strip() and v is not None and str(v).strip()
        }
        node_entries = []
        unassigned_nodes: list[str] = []
        for nid, (x, y) in sorted(positions.items()):
            fid = resolved_floors.get(nid)
            z_val = round(elev_by_floor.get(fid, 0.0), 3) if fid else 0.0
            entry: dict[str, Any] = {
                "id": nid,
                "x": round(x, 3),
                "y": round(y, 3),
                "z": z_val,
                "floor_id": fid,
            }
            if nid in ha_map:
                raw_ha = ha_map.get(nid)
                entry["ha_floor_id"] = str(raw_ha).strip() if raw_ha else None
            if not fid:
                unassigned_nodes.append(nid)
            node_entries.append(entry)

        normalized_stairs = [
            dict(s) for s in (stairs or ()) if isinstance(s, Mapping)
        ]
        return SpatialMapResult(
            bounds={"width_m": width_m, "height_m": height_m},
            nodes=node_entries,
            inferred_walls=walls,
            floors=normalized_floors,
            stairs=normalized_stairs,
            node_floor_overrides=clean_overrides,
            unassigned_nodes=sorted(unassigned_nodes),
        )

    node_entries = [
        {"id": nid, "x": round(x, 3), "y": round(y, 3)}
        for nid, (x, y) in sorted(positions.items())
    ]

    return SpatialMapResult(
        bounds={"width_m": width_m, "height_m": height_m},
        nodes=node_entries,
        inferred_walls=walls,
    )


def rect_polygon(
    x: float,
    y: float,
    width_m: float,
    height_m: float,
) -> list[list[float]]:
    """Build a closed 5-vertex rectangular polygon rounded to 3 decimal places."""
    x0 = round(float(x), 3)
    y0 = round(float(y), 3)
    x1 = round(x0 + float(width_m), 3)
    y1 = round(y0 + float(height_m), 3)
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


def _parse_polygon_points(polygon: Any) -> list[list[float]]:
    if not isinstance(polygon, Sequence) or isinstance(polygon, (str, bytes)):
        return []
    pts: list[list[float]] = []
    for pt in polygon:
        if not isinstance(pt, Sequence) or isinstance(pt, (str, bytes)) or len(pt) < 2:
            continue
        try:
            px = float(pt[0])
            py = float(pt[1])
        except (TypeError, ValueError):
            continue
        if math.isfinite(px) and math.isfinite(py):
            pts.append([round(px, 3), round(py, 3)])
    if len(pts) >= 3 and pts[0] != pts[-1]:
        pts.append(list(pts[0]))
    return pts


def polygon_bbox(polygon: Any) -> tuple[float, float, float, float] | None:
    """Return (min_x, min_y, width_m, height_m) for a polygon with >= 3 finite points."""
    if not isinstance(polygon, Sequence) or isinstance(polygon, (str, bytes)):
        return None
    xs: list[float] = []
    ys: list[float] = []
    for pt in polygon:
        if not isinstance(pt, Sequence) or isinstance(pt, (str, bytes)) or len(pt) < 2:
            continue
        try:
            px = float(pt[0])
            py = float(pt[1])
        except (TypeError, ValueError):
            continue
        if math.isfinite(px) and math.isfinite(py):
            xs.append(px)
            ys.append(py)
    if len(xs) < 3:
        return None
    min_x = round(min(xs), 3)
    min_y = round(min(ys), 3)
    width_m = round(max(0.0, max(xs) - min_x), 3)
    height_m = round(max(0.0, max(ys) - min_y), 3)
    return (min_x, min_y, width_m, height_m)


def _boxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    tol: float = 0.05,
) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if ax + aw <= bx + tol or bx + bw <= ax + tol:
        return False
    if ay + ah <= by + tol or by + bh <= ay + tol:
        return False
    return True


def generate_initial_room_layouts(
    rooms: Iterable[Mapping[str, Any]] | None,
    *,
    room_layouts: Mapping[str, Mapping[str, Any]] | None = None,
    default_width_m: float = 4.0,
    default_height_m: float = 3.5,
    margin_m: float = 0.6,
    gap_m: float = 0.4,
) -> list[dict[str, Any]]:
    """Ensure every room has valid geometry, prioritizing saved room_layouts over auto-grid."""
    overrides = {
        str(k).strip(): v
        for k, v in (room_layouts or {}).items()
        if str(k).strip() and isinstance(v, Mapping)
    }

    combined: list[dict[str, Any]] = []
    seen_areas: set[str] = set()
    for raw_room in rooms or ():
        if not isinstance(raw_room, Mapping):
            continue
        area_id = str(raw_room.get("area_id") or "").strip()
        if not area_id or area_id in seen_areas:
            continue
        seen_areas.add(area_id)
        combined.append(dict(raw_room))

    for area_id, ov in overrides.items():
        if area_id in seen_areas:
            continue
        seen_areas.add(area_id)
        entry: dict[str, Any] = {
            "area_id": area_id,
            "name": str(ov.get("name") or area_id).strip() or area_id,
        }
        if "floor_id" in ov:
            raw_fid = ov.get("floor_id")
            entry["floor_id"] = str(raw_fid).strip() if raw_fid else None
        combined.append(entry)

    existing_boxes_by_floor: dict[str, list[tuple[float, float, float, float]]] = {}
    pending_indices_by_floor: dict[str, list[int]] = {}

    for idx, room in enumerate(combined):
        area_id = str(room.get("area_id") or "").strip()
        ov = overrides.get(area_id)
        if ov is not None:
            if ov.get("name"):
                room["name"] = str(ov["name"]).strip() or room.get("name") or area_id
            if "floor_id" in ov:
                raw_fid = ov.get("floor_id")
                room["floor_id"] = str(raw_fid).strip() if raw_fid else None

            ov_poly = _parse_polygon_points(ov.get("polygon"))
            ov_bbox = polygon_bbox(ov_poly) if ov_poly else None
            if ov_bbox is not None:
                room["polygon"] = ov_poly
                room["x"], room["y"], room["width_m"], room["height_m"] = ov_bbox
            else:
                try:
                    ox = float(ov.get("x"))  # type: ignore[arg-type]
                    oy = float(ov.get("y"))  # type: ignore[arg-type]
                    ow = float(ov.get("width_m"))  # type: ignore[arg-type]
                    oh = float(ov.get("height_m"))  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    ox = oy = ow = oh = math.nan
                if (
                    math.isfinite(ox)
                    and math.isfinite(oy)
                    and math.isfinite(ow)
                    and math.isfinite(oh)
                    and ow > 0.0
                    and oh > 0.0
                ):
                    room["x"] = round(ox, 3)
                    room["y"] = round(oy, 3)
                    room["width_m"] = round(ow, 3)
                    room["height_m"] = round(oh, 3)
                    room["polygon"] = rect_polygon(ox, oy, ow, oh)

        floor_key = str(room.get("floor_id") or "").strip() or "__default__"
        bbox = polygon_bbox(room.get("polygon"))
        if bbox is not None:
            room.setdefault("x", bbox[0])
            room.setdefault("y", bbox[1])
            room.setdefault("width_m", bbox[2])
            room.setdefault("height_m", bbox[3])
            existing_boxes_by_floor.setdefault(floor_key, []).append(bbox)
        else:
            pending_indices_by_floor.setdefault(floor_key, []).append(idx)

    for floor_key, pending_indices in pending_indices_by_floor.items():
        existing_boxes = existing_boxes_by_floor.setdefault(floor_key, [])
        cols = max(1, math.ceil(math.sqrt(max(1, len(existing_boxes) + len(pending_indices)))))
        cell_idx = 0
        w = round(float(default_width_m), 3)
        h = round(float(default_height_m), 3)
        for room_idx in pending_indices:
            while True:
                col = cell_idx % cols
                row = cell_idx // cols
                x = round(float(margin_m) + col * (w + float(gap_m)), 3)
                y = round(float(margin_m) + row * (h + float(gap_m)), 3)
                candidate = (x, y, w, h)
                cell_idx += 1
                if not any(_boxes_overlap(candidate, box) for box in existing_boxes):
                    break
            room = combined[room_idx]
            room["x"] = x
            room["y"] = y
            room["width_m"] = w
            room["height_m"] = h
            room["polygon"] = rect_polygon(x, y, w, h)
            existing_boxes.append(candidate)

    return combined


def compute_plan_bounds(
    rooms: Iterable[Mapping[str, Any]] | None = None,
    positions: Mapping[str, tuple[float, float]] | None = None,
    *,
    margin_m: float = 0.6,
) -> dict[str, float]:
    """Compute positive canvas bounds covering all room polygons and node positions."""
    xs: list[float] = []
    ys: list[float] = []
    for room in rooms or ():
        if not isinstance(room, Mapping):
            continue
        poly = room.get("polygon")
        if not isinstance(poly, Sequence) or isinstance(poly, (str, bytes)):
            continue
        for pt in poly:
            if not isinstance(pt, Sequence) or isinstance(pt, (str, bytes)) or len(pt) < 2:
                continue
            try:
                px = float(pt[0])
                py = float(pt[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(px) and math.isfinite(py):
                xs.append(px)
                ys.append(py)

    for pos in (positions or {}).values():
        if isinstance(pos, Sequence) and len(pos) >= 2:
            try:
                px = float(pos[0])
                py = float(pos[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(px) and math.isfinite(py):
                xs.append(px)
                ys.append(py)

    if not xs or not ys:
        return {"width_m": 0.0, "height_m": 0.0}

    min_x = min(xs)
    max_x = max(xs)
    min_y = min(ys)
    max_y = max(ys)

    width_m = (
        round(max_x + min(min_x, float(margin_m)), 3)
        if min_x > 0.0
        else round(max(0.0, max_x - min_x), 3)
    )
    height_m = (
        round(max_y + min(min_y, float(margin_m)), 3)
        if min_y > 0.0
        else round(max(0.0, max_y - min_y), 3)
    )
    return {"width_m": width_m, "height_m": height_m}


def place_nodes_with_rooms_and_overrides(
    node_ids: Iterable[str],
    *,
    rooms: Iterable[Mapping[str, Any]] | None = None,
    node_areas: Mapping[str, str | None] | None = None,
    resolved_node_floors: Mapping[str, str | None] | None = None,
    saved_node_positions: Mapping[str, Any] | None = None,
    radio_positions: Mapping[str, tuple[float, float]] | None = None,
    radio_linked_nodes: set[str] | None = None,
    bounds: Mapping[str, float] | None = None,
) -> dict[str, tuple[float, float]]:
    """Place nodes honoring user overrides, assigned room polygons, radio alignment, and anti-stacking."""
    ordered_ids = sorted({str(nid).strip() for nid in node_ids if str(nid).strip()})
    if not ordered_ids:
        return {}

    placed: dict[str, tuple[float, float]] = {}

    # Normalize saved user node_positions overrides (highest priority).
    saved_clean: dict[str, tuple[float, float]] = {}
    for raw_nid, raw_pos in (saved_node_positions or {}).items():
        nid = str(raw_nid or "").strip()
        if not nid:
            continue
        x_val = y_val = math.nan
        if isinstance(raw_pos, Mapping):
            try:
                x_val = float(raw_pos["x"])
                y_val = float(raw_pos["y"])
            except (KeyError, TypeError, ValueError):
                continue
        elif isinstance(raw_pos, Sequence) and not isinstance(raw_pos, (str, bytes)) and len(raw_pos) >= 2:
            try:
                x_val = float(raw_pos[0])
                y_val = float(raw_pos[1])
            except (TypeError, ValueError):
                continue
        if math.isfinite(x_val) and math.isfinite(y_val):
            saved_clean[nid] = (round(x_val, 3), round(y_val, 3))

    rooms_by_area: dict[str, tuple[float, float, float, float]] = {}
    rooms_by_floor: dict[str, list[tuple[float, float, float, float]]] = {}
    all_bboxes: list[tuple[float, float, float, float]] = []
    for room in rooms or ():
        if not isinstance(room, Mapping):
            continue
        area_id = str(room.get("area_id") or "").strip()
        bbox = polygon_bbox(room.get("polygon"))
        if bbox is None:
            continue
        if area_id:
            rooms_by_area[area_id] = bbox
        floor_key = str(room.get("floor_id") or "").strip() or "__default__"
        rooms_by_floor.setdefault(floor_key, []).append(bbox)
        all_bboxes.append(bbox)

    # Step A: User overrides.
    for nid in ordered_ids:
        if nid in saved_clean:
            placed[nid] = saved_clean[nid]

    # Step B: Room-attached nodes without saved override.
    area_groups: dict[str, list[str]] = {}
    area_map = node_areas or {}
    for nid in ordered_ids:
        if nid in placed:
            continue
        area_id = str(area_map.get(nid) or "").strip()
        if area_id and area_id in rooms_by_area:
            area_groups.setdefault(area_id, []).append(nid)

    for area_id, group_nids in area_groups.items():
        min_x, min_y, raw_w, raw_h = rooms_by_area[area_id]
        w = max(0.4, raw_w)
        h = max(0.4, raw_h)
        k = len(group_nids)
        cols = math.ceil(math.sqrt(k))
        rows = math.ceil(k / cols)
        for idx, nid in enumerate(group_nids):
            col = idx % cols
            row = idx // cols
            px = round(min_x + w * (0.25 + 0.5 * (col + 0.5) / cols), 3)
            py = round(min_y + h * (0.25 + 0.5 * (row + 0.5) / rows), 3)
            placed[nid] = (px, py)

    # Step C: Radio-linked unanchored nodes.
    linked_set = radio_linked_nodes or set()
    radio_map = radio_positions or {}
    remaining_radio = [
        nid for nid in ordered_ids if nid not in placed and nid in linked_set and nid in radio_map
    ]
    if remaining_radio:
        aligned_radio: dict[str, tuple[float, float]] = dict(radio_map)
        common_anchors = [nid for nid in placed if nid in radio_map]
        if len(common_anchors) >= 2:
            aligned_radio = align_positions_procrustes(radio_map, placed)
        elif rooms_by_area:
            plan_bounds = compute_plan_bounds(rooms)
            cx = max(2.0, plan_bounds["width_m"] / 2.0)
            cy = max(1.8, plan_bounds["height_m"] / 2.0)
            r_xs = [radio_map[nid][0] for nid in radio_map]
            r_ys = [radio_map[nid][1] for nid in radio_map]
            rcx = sum(r_xs) / len(r_xs)
            rcy = sum(r_ys) / len(r_ys)
            aligned_radio = {
                nid: (
                    round(max(0.4, pos[0] - rcx + cx), 3),
                    round(max(0.4, pos[1] - rcy + cy), 3),
                )
                for nid, pos in radio_map.items()
            }

        candidate_pts = [aligned_radio[nid] for nid in remaining_radio if nid in aligned_radio]
        all_zero_collapse = len(candidate_pts) > 1 and all(
            abs(pt[0]) < 1e-6 and abs(pt[1]) < 1e-6 for pt in candidate_pts
        )
        if not all_zero_collapse:
            for nid in remaining_radio:
                if nid in aligned_radio:
                    px, py = aligned_radio[nid]
                    placed[nid] = (round(px, 3), round(py, 3))

    # Step D: Remaining unanchored nodes without radio links -> anti-stacking distribution.
    floor_map = resolved_node_floors or {}
    unplaced_by_floor: dict[str, list[str]] = {}
    for nid in ordered_ids:
        if nid not in placed:
            fkey = str(floor_map.get(nid) or "").strip() or "__unassigned__"
            unplaced_by_floor.setdefault(fkey, []).append(nid)

    overall_bounds = (
        dict(bounds)
        if isinstance(bounds, Mapping)
        and float(bounds.get("width_m", 0.0) or 0.0) > 0.0
        and float(bounds.get("height_m", 0.0) or 0.0) > 0.0
        else compute_plan_bounds(rooms)
    )

    for floor_key, group_nids in unplaced_by_floor.items():
        floor_boxes = rooms_by_floor.get(floor_key) or all_bboxes
        if floor_boxes:
            f_min_x = min(b[0] for b in floor_boxes)
            f_min_y = min(b[1] for b in floor_boxes)
            f_max_x = max(b[0] + b[2] for b in floor_boxes)
            f_max_y = max(b[1] + b[3] for b in floor_boxes)
            fw = max(4.0, f_max_x - f_min_x)
            fh = max(3.5, f_max_y - f_min_y)
            cx = max(2.0, (f_min_x + f_max_x) / 2.0)
            cy = max(1.8, (f_min_y + f_max_y) / 2.0)
        else:
            fw = max(4.0, float(overall_bounds.get("width_m", 0.0) or 8.0))
            fh = max(3.5, float(overall_bounds.get("height_m", 0.0) or 6.0))
            cx = max(2.0, fw / 2.0)
            cy = max(1.8, fh / 2.0)

        k = len(group_nids)
        if k == 1:
            placed[group_nids[0]] = (round(cx, 3), round(cy, 3))
        else:
            rx = max(1.0, min(fw * 0.28, 2.6))
            ry = max(0.85, min(fh * 0.28, 2.1))
            for idx, nid in enumerate(group_nids):
                angle = 2.0 * math.pi * idx / k
                px = round(max(0.4, cx + rx * math.cos(angle)), 3)
                py = round(max(0.4, cy + ry * math.sin(angle)), 3)
                placed[nid] = (px, py)

    return {nid: placed[nid] for nid in ordered_ids}
