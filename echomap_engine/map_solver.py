"""2D spatial reconstruction (classical MDS) and wall inference for EchoMap."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Iterable, Mapping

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

    def lqi_to_distance_m(self, lqi: float) -> float:
        """Convert Zigbee LQI to a clamped pseudo-distance in meters."""
        pl_db = self.lqi_to_path_loss_db(lqi)
        exponent = (pl_db - self.pl0_db) / (10.0 * self.path_loss_exponent)
        dist = self.d0_m * (10.0**exponent)
        return min(self.max_distance_m, max(self.min_distance_m, dist))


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
) -> dict[str, tuple[float, float]]:
    """Compute 2D (x, y) coordinates of fixed nodes using classical MDS.

    FTM distances (in meters) override Zigbee LQI pseudo-distances when both are
    present. Missing links in partial graphs are completed via Floyd-Warshall
    shortest paths before double-centering.
    """
    radio_model = model or RadioPropagationModel()
    ftm_pairs = _normalize_pairwise_map(ftm_distances, positive_only=True)
    lqi_pairs = _normalize_pairwise_map(lqi_matrix, positive_only=False)
    nodes = _collect_node_ids(ftm_pairs, lqi_pairs, node_ids)

    n = len(nodes)
    if n == 0:
        return {}
    if n == 1:
        return {nodes[0]: (0.0, 0.0)}

    index_by_id = {nid: idx for idx, nid in enumerate(nodes)}
    dist = np.full((n, n), np.inf, dtype=np.float64)
    np.fill_diagonal(dist, 0.0)

    # Populate LQI pseudo-distances first, then let FTM override where measured.
    for (a, b), lqi in lqi_pairs.items():
        i, j = index_by_id[a], index_by_id[b]
        d_lqi = radio_model.lqi_to_distance_m(lqi)
        dist[i, j] = d_lqi
        dist[j, i] = d_lqi

    for (a, b), d_ftm in ftm_pairs.items():
        i, j = index_by_id[a], index_by_id[b]
        dist[i, j] = d_ftm
        dist[j, i] = d_ftm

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

    def to_dict(self) -> dict[str, Any]:
        """Serialize wall segment in the roadmap WebSocket/JSON schema."""
        return {
            "from": [round(self.start[0], 3), round(self.start[1], 3)],
            "to": [round(self.end[0], 3), round(self.end[1], 3)],
            "attenuation_db": round(self.attenuation_db, 2),
            "type": self.wall_type,
        }


def infer_walls(
    positions: Mapping[str, tuple[float, float]],
    lqi_matrix: Mapping[tuple[str, str], float] | None = None,
    *,
    model: RadioPropagationModel | None = None,
    max_pair_distance_m: float = 6.0,
    partition_threshold_db: float = 6.0,
    load_bearing_threshold_db: float = 12.0,
    wall_segment_length_m: float = 1.6,
) -> list[InferredWall]:
    """Infer wall segments for nearby node pairs exhibiting excess path loss."""
    radio_model = model or RadioPropagationModel()
    lqi_pairs = _normalize_pairwise_map(lqi_matrix, positive_only=False)
    half_len = max(0.1, float(wall_segment_length_m) / 2.0)

    walls: list[InferredWall] = []
    for (a, b), lqi in sorted(lqi_pairs.items()):
        if a not in positions or b not in positions:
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

        walls.append(
            InferredWall(
                start=(mid_x - half_len * nx, mid_y - half_len * ny),
                end=(mid_x + half_len * nx, mid_y + half_len * ny),
                attenuation_db=excess_db,
                wall_type=wall_type,
                node_pair=(a, b),
            )
        )

    return walls


@dataclass(frozen=True, slots=True)
class SpatialMapResult:
    """Reconstructed 2D floorplan topology compatible with roadmap JSON schema."""

    bounds: dict[str, float]
    nodes: list[dict[str, Any]]
    inferred_walls: list[InferredWall]

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable map payload."""
        return {
            "bounds": dict(self.bounds),
            "nodes": [dict(node) for node in self.nodes],
            "inferred_walls": [wall.to_dict() for wall in self.inferred_walls],
        }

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
) -> SpatialMapResult:
    """Run 2D MDS projection and wall inference to produce a SpatialMapResult."""
    radio_model = model or RadioPropagationModel()
    positions = solve_node_positions(
        ftm_distances=ftm_distances,
        lqi_matrix=lqi_matrix,
        node_ids=node_ids,
        model=radio_model,
        previous_positions=previous_positions,
    )
    walls = infer_walls(
        positions,
        lqi_matrix=lqi_matrix,
        model=radio_model,
        max_pair_distance_m=max_wall_pair_distance_m,
        partition_threshold_db=partition_threshold_db,
        load_bearing_threshold_db=load_bearing_threshold_db,
    )

    if positions:
        xs = [pos[0] for pos in positions.values()]
        ys = [pos[1] for pos in positions.values()]
        width_m = round(max(xs) - min(xs), 3)
        height_m = round(max(ys) - min(ys), 3)
    else:
        width_m = 0.0
        height_m = 0.0

    node_entries = [
        {"id": nid, "x": round(x, 3), "y": round(y, 3)}
        for nid, (x, y) in sorted(positions.items())
    ]

    return SpatialMapResult(
        bounds={"width_m": width_m, "height_m": height_m},
        nodes=node_entries,
        inferred_walls=walls,
    )
