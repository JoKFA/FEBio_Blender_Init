"""The tet mesh of one soft tissue, generated when a scene revision is published (ADR-64, T-57).

A regular lattice of cubes (edge `cell_mm`, 6 tets each, the cut mirrored across the midline x = 0) whose material is
decided on a fine layer by the rounded generalised winding number of the tissue's surface. With `split_openings` the
lattice nodes are copied per connected piece of material in each cube, the seams of real openings (a surface of genus
>= 1, or a slit deeper than half a cell) are refined to the tip size, and on every seam that was cut (at least one pair
split) the elements of the stretch still welded at its end are marked as tips. Without it (welded) every lattice node
has one copy, nothing is searched or refined. Every surface row is owned by one tet of its own side, with barycentric
weights in that tet's stored node order; in split mode the owner holds material of the row's own sheet, and a row
with material near it but none of its own sheet is refused.

The rules, constants and processing order are those of the T-57 S1 reference generator
(`spike/cc_lattice/t57/gen57.py --ref [--mode welded]`): the nodes, tets and ownership are bit-identical to it, and
node and tet order follow its processing order; its tip set also marked seams cut nowhere. Changing any rule or
constant changes `GENERATOR`.

Pure numpy, scipy and libigl: no Blender, no files, no random numbers, no clock. Units are mm.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import numbers
import struct
from collections import defaultdict

import igl
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

from asrp_core import tetmesh

GENERATOR = "asrp-tetgen/1"
# The exact library versions the generator was built against: the decisions compare SciPy Dijkstra distances, KD-tree
# pairs and libigl winding numbers, so another version may give other bytes.
LIBRARIES = {"libigl": "2.6.3", "scipy": "1.18.1", "numpy": "2.5.4"}

FINE_MAX_MM = 0.53  # the fine layer's spacing is at most this
TIP_MM = 3.2  # tip elements: the cell halved until its edge is at most this
SUB = 16  # integer sub-units per fine step for lattice node keys (room for the tip refinement's midpoints)
MARGIN = 3  # fine steps of margin around the surface
EPS = 1e-9  # triangle-edge intersection tolerance (barycentric)
MIN_NODES = 3  # a piece of an element needs this many fine material nodes
HALVING_CAP = 2  # the fine layer is halved at most this often
GAP_R_MM = 3.0  # gap pairs: surface rows at most this far apart
FACING = 0.3  # gap pairs: each row's normal points at the other by at least this cosine
MEM_BASE_MB, MEM_B_PER_NODE, MEM_B_PER_MAT = 200.0, 100.0, 300.0  # S1's upper envelope of the measured peaks
MEM_BUDGET_MB = 8 * 1024.0
MAX_FINE_NODES = 2**31 - 1  # scipy sparse int32 indices and int32 winding arrays
WEIGHT_TOL = 1e-9  # ownership: weights sum to 1 and reproduce the row within this (mm)

# 6 tets per cube along the diagonal (0,0,0) -> (1,1,1), one per order of the axes (the welded lattice's cut).
_EYE = np.eye(3, dtype=int)
_KUHN = np.array([[np.zeros(3, int), _EYE[a], _EYE[a] + _EYE[b], np.ones(3, int)]
                  for a, b, _ in itertools.permutations(range(3))])


class GenerationError(ValueError):
    """A refusal of `generate` or a check; `check` names it, `details` holds JSON-able numbers."""

    def __init__(self, check: str, message: str = "", **details):
        super().__init__(message or check)
        self.check = check
        self.details = details


class _NoMaterial(Exception):
    """A surface row with no fine material near it: the fine layer is too coarse here."""


# --- public entry points -------------------------------------------------------------------------------------------


def generate(vertices_mm, flat, offsets, cell_mm, split_openings, *, progress=None,
             material_tolerance=0.01) -> tetmesh.GeneratedMesh:
    """The `asrp-tetmesh/2` mesh of one tissue surface: rows `vertices_mm` (N, 3) mm, polygon i is
    `flat[offsets[i]:offsets[i+1]]`. Raises GenerationError naming the refusal or the failed check.

    `progress(step)` is called with short step names; an exception it raises propagates unchanged. `material_tolerance`
    is the allowed |kept / surface volume - 1|; None records the numbers without refusing (tests only)."""
    V, F, flat, offsets, cell = _validate(vertices_mm, flat, offsets, cell_mm, split_openings, progress,
                                          material_tolerance)
    tip = _tip_divisor(cell)
    fd0 = _fine_divisor(cell, tip)
    welded = not split_openings
    h = 0
    while True:
        fine_div = fd0 * 2**h
        n_fine, est_mb = _fine_nodes_for(V, F, cell, fine_div)
        if n_fine > MAX_FINE_NODES or est_mb > MEM_BUDGET_MB:
            raise GenerationError("size_limit", f"the fine layer would have {n_fine} nodes (estimated peak "
                                  f"{est_mb / 1024:.1f} GiB; limits {MAX_FINE_NODES} nodes, {MEM_BUDGET_MB / 1024:.0f} GiB) "
                                  f"at fine halving {h}", fine_nodes=int(n_fine), estimate_gib=float(est_mb / 1024))
        if progress:
            progress(f"fine layer {fine_div}")
        try:
            res = _build(V, F, cell, fine_div, tip, welded, progress)
        except _NoMaterial as exc:
            if h >= HALVING_CAP:
                raise GenerationError("halving_cap", f"{exc} after {h} halvings of the fine layer",
                                      reason="no_material", fine_halvings=h) from None
            h += 1
            continue
        if progress:
            progress("split neighbours")
        n_split = _split_pairs(res["tets"], res["own_tet"], res["tet_cube"], F, len(V))
        if n_split == 0:
            break
        if h >= HALVING_CAP:
            raise GenerationError("halving_cap", f"{n_split} surface neighbours are still split after {h} halvings of "
                                  "the fine layer", reason="split_neighbours", fine_halvings=h, split_neighbours=n_split)
        h += 1
    if progress:
        progress("checks")
    if material_tolerance is not None:
        check_material_volume(res["material_mm3"], res["surface_mm3"], material_tolerance)
    measured = check_mesh(V, flat, offsets, res["nodes"], res["tets"], res["own_tet"], res["own_bary"], res["tip"],
                          split_openings=split_openings)
    checks = {"pieces": measured["pieces"], "surface_pieces": measured["surface_pieces"],
              "material_mm3": res["material_mm3"], "surface_mm3": res["surface_mm3"], "split_neighbours": n_split,
              "extrapolated_rows": measured["extrapolated_rows"], "min_bary": measured["min_bary"],
              "min_volume_mm3": measured["min_volume_mm3"], "min_dihedral_deg": measured["min_dihedral_deg"],
              "fallback_rows": res["fallback_rows"]}
    surface_sha = _surface_reference_sha256(V, flat, offsets)
    params = {"cell_mm": cell, "split_openings": split_openings, "midline_x_mm": 0.0,
              "origin_mm": [float(x) for x in res["origin"]], "fine_dx_mm": cell / fine_div, "fine_halvings": h,
              "tip_mm": cell / tip if tip and not welded else None, "tip_divisor": tip if not welded else None}
    meta = {"format": tetmesh.FORMAT, "format_version": tetmesh.FORMAT_VERSION_GENERATED,
            "kind": tetmesh.KIND_GENERATED, "units": "mm", "up_axis": "z", "mm_per_scene_unit": 1.0,
            "generator": GENERATOR, "params": params,
            "source": {"surface_reference_sha256": surface_sha, "vertex_count": len(V), "face_count": len(offsets) - 1},
            "key_sha256": tetmesh.generated_key_sha256(cell, GENERATOR, split_openings, surface_sha),
            "content_sha256": tetmesh.content_sha256(res["nodes"], res["tets"]),
            "ownership_sha256": tetmesh.ownership_sha256(res["own_tet"], res["own_bary"]),
            "openings": res["openings"], "checks": checks}
    return tetmesh.GeneratedMesh(res["nodes"], res["tets"], res["own_tet"], res["own_bary"], res["tip"], meta)


def check_mesh(vertices_mm, flat, offsets, nodes, tets, own_tet, own_bary, tip_tets, *, split_openings) -> dict:
    """ADR-64 item 4 on the final arrays, in this order: pieces, owned rows, rest positions, positive volume, minimum
    volume, minimum dihedral, face multiplicity (welded only), tip set. Raises GenerationError on the first failure;
    returns the measured numbers."""
    V = np.asarray(vertices_mm, dtype=np.float64)
    nodes = np.asarray(nodes, dtype=np.float64)
    tets = np.asarray(tets, dtype=np.int64)
    pieces = _node_pieces(tets, len(nodes))
    surface_pieces = _surface_pieces(len(V), np.asarray(flat, np.int64), np.asarray(offsets, np.int64))
    if pieces > surface_pieces or (split_openings and pieces < surface_pieces):
        raise GenerationError("pieces", f"the tets make {pieces} pieces, the surface {surface_pieces}"
                              + ("" if pieces > surface_pieces else " (split mode needs as many)"),
                              pieces=pieces, surface_pieces=surface_pieces)
    own_tet = np.asarray(own_tet)
    own_bary = np.asarray(own_bary, dtype=np.float64)
    if (own_tet.shape != (len(V),) or own_bary.shape != (len(V), 4) or own_tet.dtype.kind not in "iu"
            or (len(V) and (own_tet.min() < 0 or own_tet.max() >= len(tets))) or not np.isfinite(own_bary).all()):
        raise GenerationError("unowned_rows", f"not every one of the {len(V)} surface rows has an owner tet with finite "
                              "weights", rows=len(V))
    sums = own_bary.sum(axis=1)
    rest = np.einsum("rk,rkj->rj", own_bary, nodes[tets[own_tet]])
    off_sum = float(np.abs(sums - 1).max()) if len(V) else 0.0
    off_rest = float(np.linalg.norm(rest - V, axis=1).max()) if len(V) else 0.0
    if off_sum > WEIGHT_TOL or off_rest > WEIGHT_TOL:
        raise GenerationError("ownership_rest", f"owner weights are off by {off_sum:.3g} from summing to 1 or put a row "
                              f"{off_rest:.3g} mm from where it is", sum_error=off_sum, rest_error_mm=off_rest)
    vols = tetmesh.signed_volumes(nodes, tets)
    if not np.isfinite(vols).all() or (vols <= 0).any():
        raise GenerationError("positive_volume", f"{int((~(vols > 0)).sum())} tets are inverted, flat or not finite",
                              tets=int((~(vols > 0)).sum()))
    min_volume = float(vols.min())
    if min_volume <= tetmesh.MIN_TET_VOLUME_MM3:
        raise GenerationError("min_volume", f"a tet has a volume of {min_volume:.3g} mm3 (need more than "
                              f"{tetmesh.MIN_TET_VOLUME_MM3:g})", value=min_volume)
    min_dihedral = float(tetmesh.min_dihedral_deg(nodes, tets).min())
    if min_dihedral <= tetmesh.MIN_DIHEDRAL_DEG:
        raise GenerationError("min_dihedral", f"a tet has a dihedral angle of {min_dihedral:.3g} degrees (need more than "
                              f"{tetmesh.MIN_DIHEDRAL_DEG:g})", value=min_dihedral)
    if not split_openings:
        faces = np.sort(tets[:, [[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]]].reshape(-1, 3), axis=1)
        most = int(np.unique(faces, axis=0, return_counts=True)[1].max())
        if most > 2:
            raise GenerationError("face_multiplicity", f"a face is shared by {most} tets in a welded mesh", value=most)
    tips = np.asarray(tip_tets)
    if (tips.ndim != 1 or (len(tips) and tips.dtype.kind not in "iu") or (len(tips) and (tips.min() < 0 or tips.max() >= len(tets)))
            or (np.diff(tips) <= 0).any() or (len(tips) and not split_openings)):
        raise GenerationError("tip_set", "the tip set must be strictly increasing tet indices, and empty when welded",
                              tips=len(tips))
    return {"pieces": pieces, "surface_pieces": surface_pieces,
            "extrapolated_rows": int((own_bary.min(axis=1) < -1e-12).sum()) if len(V) else 0,
            "min_bary": float(own_bary.min()) if len(V) else 0.0, "min_volume_mm3": min_volume,
            "min_dihedral_deg": min_dihedral}


def check_material_volume(kept_mm3, surface_mm3, tolerance=0.01) -> float:
    """The fine layer's kept material against the winding-weighted surface volume; returns kept / surface."""
    kept, surface = float(kept_mm3), float(surface_mm3)
    ratio = kept / surface if math.isfinite(surface) and surface > 0 else math.nan
    if not (math.isfinite(kept) and math.isfinite(ratio) and abs(ratio - 1) <= tolerance):
        raise GenerationError("material_volume", f"the fine layer keeps {kept:.6g} mm3 of a surface volume of "
                              f"{surface:.6g} mm3 (allowed {tolerance:.0%} off)", kept=kept, surface=surface)
    return ratio


# --- input -----------------------------------------------------------------------------------------------------------


def _refuse(message: str):
    raise GenerationError("invalid_input", message)


def _validate(vertices_mm, flat, offsets, cell_mm, split_openings, progress, tolerance):
    if not isinstance(split_openings, bool):
        _refuse(f"split_openings must be a bool, not {type(split_openings).__name__}")
    if isinstance(cell_mm, bool) or not isinstance(cell_mm, numbers.Real) or not math.isfinite(cell_mm) or cell_mm <= 0:
        _refuse(f"cell_mm must be a finite number > 0, not {cell_mm!r}")
    if tolerance is not None and (isinstance(tolerance, bool) or not isinstance(tolerance, numbers.Real)
                                  or not math.isfinite(tolerance) or tolerance <= 0):
        _refuse(f"material_tolerance must be None or a finite number > 0, not {tolerance!r}")
    if progress is not None and not callable(progress):
        _refuse("progress must be callable")
    V = np.asarray(vertices_mm)
    if V.dtype != np.float64 or V.ndim != 2 or V.shape[1] != 3 or len(V) == 0:
        _refuse(f"vertices_mm must be an (N, 3) float64 array with N > 0, not {V.dtype} {V.shape}")
    if not np.isfinite(V).all():
        _refuse("vertices_mm has a coordinate that is not finite")
    flat, offsets = np.asarray(flat), np.asarray(offsets)
    for name, a in (("flat", flat), ("offsets", offsets)):
        if a.ndim != 1 or (a.dtype.kind not in "iu" and len(a)):
            _refuse(f"{name} must be a 1-D integer array, not {a.dtype} {a.shape}")
    flat, offsets = flat.astype(np.int64), offsets.astype(np.int64)
    if len(offsets) < 2:
        _refuse("there are no faces")
    if offsets[0] != 0 or offsets[-1] != len(flat) or (np.diff(offsets) < 0).any():
        _refuse("offsets must start at 0, never decrease and end at len(flat)")
    if (np.diff(offsets) < 3).any():
        _refuse("a face has fewer than 3 corners")
    if flat.min() < 0 or flat.max() >= len(V):
        _refuse(f"a face corner is outside rows [0, {len(V)})")
    V = V.copy()
    corners = np.diff(offsets)
    first = np.repeat(offsets[:-1], corners - 2)
    k = np.arange(len(first)) - np.repeat(np.cumsum(corners - 2) - (corners - 2), corners - 2) + 1
    F = np.stack([flat[first], flat[first + k], flat[first + k + 1]], axis=1)  # fan per polygon, in polygon order
    return V, F, flat, offsets, float(cell_mm)


def _surface_reference_sha256(V, flat, offsets) -> str:
    """scene_view.reference_sha256 of the rows and polygons (ASRP-REST-1: NUL, u64 vertex count, xyz <f8 with -0.0 as
    0.0, u64 face count, then per face the u64 corner count and u64 rows)."""
    rows = np.asarray(V, dtype="<f8").reshape(-1, 3) + 0.0
    counts = np.diff(offsets)
    record = np.empty(len(flat) + len(counts), dtype="<u8")
    starts = offsets[:-1] + np.arange(len(counts))
    record[starts] = counts
    mask = np.ones(len(record), bool)
    mask[starts] = False
    record[mask] = flat
    digest = hashlib.sha256(b"ASRP-REST-1\0" + struct.pack("<Q", len(rows)))
    digest.update(np.ascontiguousarray(rows, dtype="<f8").tobytes())
    digest.update(struct.pack("<Q", len(counts)))
    digest.update(record.tobytes())
    return digest.hexdigest()


# --- sizes -----------------------------------------------------------------------------------------------------------


def _tip_divisor(cell):
    tip = 1
    while cell / tip > TIP_MM * 1.001:
        tip *= 2
    return tip if tip > 1 else None


def _fine_divisor(cell, tip):
    """The smallest 6 * 2**k with spacing <= 0.53 mm (S1's rule: start at 48, double while too coarse, halve while
    still fine enough and above 6)."""
    fd = 48
    while cell / fd > FINE_MAX_MM:
        fd *= 2
    while fd > 6 and cell / (fd // 2) <= FINE_MAX_MM:
        fd //= 2
    if tip and not (fd % tip == 0 and fd // tip >= 3):
        raise AssertionError(f"fine divisor {fd} does not fit tip divisor {tip}")
    return fd


def _grid(V, cell, fine_div):
    """Origin, lowest fine index and fine shape: x planes at multiples of the spacing from x = 0, y and z from the
    rows' minimum, a margin of MARGIN steps."""
    dx = cell / fine_div
    origin = np.array([0.0, V[:, 1].min(), V[:, 2].min()])
    lo = np.array([int(np.floor((V[:, 0].min() - origin[0]) / dx)) - MARGIN, -MARGIN, -MARGIN], np.int64)
    upper = np.ceil((V.max(0) - origin) / dx)
    shape = tuple(int(u) + MARGIN - int(lo_) + 1 for u, lo_ in zip(upper.tolist(), lo.tolist()))
    return dx, origin, lo, shape


def _fine_nodes_for(V, F, cell, fine_div):
    """Fine nodes and a peak-memory estimate (MB) before anything is allocated (material from the surface volume)."""
    dx, _, _, shape = _grid(V, cell, fine_div)
    n = math.prod(shape)
    TV = V[F]
    vol = abs(float((np.einsum("ij,ij->i", TV[:, 0], np.cross(TV[:, 1], TV[:, 2])) / 6).sum()))
    return n, MEM_BASE_MB + (n * MEM_B_PER_NODE + vol / dx**3 * MEM_B_PER_MAT) / 2**20


# --- geometry kernels ------------------------------------------------------------------------------------------------


def _barycentric(corners, points):
    """Weights of each point in its own tet: corners (v, 4, 3), points (v, 3) -> (v, 4) (as embed.barycentric)."""
    a = corners[:, 0]
    edges = np.stack([corners[:, k] - a for k in (1, 2, 3)], axis=2)
    local = np.linalg.solve(edges, (points - a)[..., None])[..., 0]
    return np.concatenate([1 - local.sum(axis=1, keepdims=True), local], axis=1)


def _seg_hits(p0, d, a, b, c, e):
    """Segments p0 + t d, t in [0, 1], against triangles (a, b, c), inclusive within e."""
    e1, e2 = b - a, c - a
    h = np.cross(d, e2)
    det = (e1 * h).sum(-1)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = p0 - a
    u = inv * (s * h).sum(-1)
    q = np.cross(s, e1)
    v = inv * (d * q).sum(-1)
    t = inv * (e2 * q).sum(-1)
    return ok & (u >= -e) & (v >= -e) & (u + v <= 1 + e) & (t >= -e) & (t <= 1 + e)


def _seg_t(p0, d, a, b, c, e):
    """As _seg_hits, also returning t."""
    e1, e2 = b - a, c - a
    h = np.cross(d, e2)
    det = (e1 * h).sum(-1)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = p0 - a
    u = inv * (s * h).sum(-1)
    q = np.cross(s, e1)
    v = inv * (d * q).sum(-1)
    t = inv * (e2 * q).sum(-1)
    return ok & (u >= -e) & (v >= -e) & (u + v <= 1 + e) & (t >= -e) & (t <= 1 + e), t


def _seg_hits_from(p, d, a, e1, e2, e):
    """_seg_hits for segments from one point p (3,) along d (n, 1, 3) against triangles with corner a and edges e1, e2
    (m, 3): the same products and sums in the same order (3-term sums left to right, as numpy reduces them), the terms
    that do not depend on d computed once per triangle."""
    d0, d1, d2 = d[..., 0], d[..., 1], d[..., 2]
    f0, f1, f2 = e2[:, 0], e2[:, 1], e2[:, 2]
    g0, g1, g2 = e1[:, 0], e1[:, 1], e1[:, 2]
    h0 = d1 * f2 - d2 * f1
    h1 = d2 * f0 - d0 * f2
    h2 = d0 * f1 - d1 * f0
    det = (g0 * h0 + g1 * h1) + g2 * h2
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = p - a
    s0, s1, s2 = s[:, 0], s[:, 1], s[:, 2]
    q0 = s1 * g2 - s2 * g1
    q1 = s2 * g0 - s0 * g2
    q2 = s0 * g1 - s1 * g0
    u = inv * ((s0 * h0 + s1 * h1) + s2 * h2)
    v = inv * ((d0 * q0 + d1 * q1) + d2 * q2)
    t = inv * ((f0 * q0 + f1 * q1) + f2 * q2)
    return ok & (u >= -e) & (v >= -e) & (u + v <= 1 + e) & (t >= -e) & (t <= 1 + e)


# --- topology helpers ------------------------------------------------------------------------------------------------


def _node_pieces(tets, n_nodes) -> int:
    """Pieces of a tet mesh, tets joined through shared nodes."""
    if len(tets) == 0:
        return 0
    M = csr_matrix((np.ones(tets.size), (np.repeat(np.arange(len(tets)), 4), tets.ravel())),
                   shape=(len(tets), max(n_nodes, int(tets.max()) + 1)))
    return int(connected_components((M @ M.T).tocsr(), directed=False)[0])


def _surface_pieces(nv, flat, offsets) -> int:
    """Pieces of a polygon surface, polygons joined through shared rows; rows no polygon uses do not count."""
    owner = np.repeat(np.arange(len(offsets) - 1), np.diff(offsets))
    A = coo_matrix((np.ones(len(flat)), (owner, flat)), shape=(len(offsets) - 1, nv)).tocsr()
    return int(connected_components((A @ A.T).tocsr(), directed=False)[0])


def _surface_pairs(F, nv):
    """Row pairs within two rings over the triangles, i < j."""
    A = coo_matrix((np.ones(6 * len(F)), (np.concatenate([F[:, 0], F[:, 1], F[:, 2], F[:, 1], F[:, 2], F[:, 0]]),
                                          np.concatenate([F[:, 1], F[:, 2], F[:, 0], F[:, 0], F[:, 1], F[:, 2]]))),
                   shape=(nv, nv)).tocsr()
    A.data[:] = 1
    R2 = (A + A @ A).tocoo()
    m = R2.row < R2.col
    return R2.row[m].astype(np.int64), R2.col[m].astype(np.int64)


def _split_pairs(tets, own_tet, tet_cube, F, nv) -> int:
    """Surface neighbours (two rings) a, b are split when their owner tets ta != tb are not joined by a chain of tets
    sharing a node, using only tets whose base cube lies in the box spanned by the base cubes of ta and tb, grown by one
    cube on every side (a long surface edge may cross several cubes between its two owners)."""
    pa, pb = _surface_pairs(F, nv)
    ta, tb = own_tet[pa], own_tet[pb]
    diff = ta != tb
    pa, pb, ta, tb = pa[diff], pb[diff], ta[diff], tb[diff]
    if not len(pa):
        return 0
    tc = np.asarray(tet_cube, np.int64)
    nn = int(tets.max()) + 1
    out = 0
    keys = np.stack([tc[ta], tc[tb]], 1).reshape(len(ta), 6)
    order = np.lexsort(keys.T[::-1])
    keys, ta, tb = keys[order], ta[order], tb[order]
    starts = np.flatnonzero(np.r_[True, (keys[1:] != keys[:-1]).any(1)])
    ends = np.r_[starts[1:], len(keys)]
    for s, e in zip(starts.tolist(), ends.tolist()):
        ca, cb = keys[s, :3], keys[s, 3:]
        ts = np.flatnonzero(((tc >= np.minimum(ca, cb) - 1) & (tc <= np.maximum(ca, cb) + 1)).all(axis=1))
        loc = {t: i for i, t in enumerate(ts.tolist())}
        M = csr_matrix((np.ones(4 * len(ts)), (np.repeat(np.arange(len(ts)), 4), tets[ts].ravel())), shape=(len(ts), nn))
        _, lab = connected_components((M @ M.T).tocsr(), directed=False)
        for k in range(s, e):
            if lab[loc[int(ta[k])]] != lab[loc[int(tb[k])]]:
                out += 1
    return out


def _row_set(a):
    """The distinct rows of an (n, 3) integer array as a set of tuples."""
    if not len(a):
        return set()
    lo = a.min(0)
    span = a.max(0) - lo + 1
    key = np.unique(((a[:, 0] - lo[0]) * span[1] + (a[:, 1] - lo[1])) * span[2] + (a[:, 2] - lo[2]))
    rows = np.stack([key // (span[1] * span[2]) + lo[0], (key // span[2]) % span[1] + lo[1], key % span[2] + lo[2]], 1)
    return set(map(tuple, rows.tolist()))


def _surface_graph(V, F):
    """Edge-length graph of the surface, every undirected edge once."""
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    wl = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
    return coo_matrix((np.concatenate([wl, wl]), (np.concatenate([E[:, 0], E[:, 1]]), np.concatenate([E[:, 1], E[:, 0]]))),
                      shape=(len(V), len(V))).tocsr()


# --- the fine layer --------------------------------------------------------------------------------------------------


_LINE_MARGIN = 1e-6  # prefilter margin (barycentric and edge fraction), far above float64 rounding of either test
_THIN = 1e-4  # a triangle whose projection along the axis is thinner than this (sine) keeps every edge of its box


def _line_edges(TV, gmin, gmax, emin, emax, ax, shape, origin, lo, dx):
    """Fine grid edges along `ax` that a triangle may cut, triangle by triangle in triangle order: a subset of the edges
    of each triangle's box (the reference tests all of them) that keeps every edge the exact test can accept. Per grid
    line through the box, only a line whose point lies in the triangle's projection (within the margin) is kept, and on
    it only the edges around the line's crossing with the triangle's plane."""
    b, c = [k for k in range(3) if k != ax]
    nb = (gmax[:, b] - gmin[:, b] + 1).astype(np.int64)
    nc = (gmax[:, c] - gmin[:, c] + 1).astype(np.int64)
    per = nb * nc
    tl = np.repeat(np.arange(len(per), dtype=np.int64), per)
    local = np.arange(len(tl), dtype=np.int64) - np.repeat(np.cumsum(per) - per, per)
    j = gmin[tl, b] + local // nc[tl]
    k = gmin[tl, c] + local % nc[tl]
    a, e1, e2 = TV[tl, 0], TV[tl, 1] - TV[tl, 0], TV[tl, 2] - TV[tl, 0]
    cross2 = e1[:, b] * e2[:, c] - e1[:, c] * e2[:, b]
    thin = np.abs(cross2) < _THIN * np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1)
    safe = np.where(thin, 1.0, cross2)
    wb = origin[b] + (j + lo[b]) * dx - a[:, b]
    wc = origin[c] + (k + lo[c]) * dx - a[:, c]
    u = (wb * e2[:, c] - wc * e2[:, b]) / safe
    v = (e1[:, b] * wc - e1[:, c] * wb) / safe
    m = _LINE_MARGIN
    inside = (u >= -m) & (v >= -m) & (u + v <= 1 + m)
    full_lo = np.maximum(emin[tl, ax], 0)
    full_hi = np.minimum(emax[tl, ax], shape[ax] - 2)
    s = (a[:, ax] + u * e1[:, ax] + v * e2[:, ax] - origin[ax]) / dx - lo[ax]  # crossing, in edge-start units
    with np.errstate(invalid="ignore"):
        i_lo = np.where(thin, full_lo, np.maximum(np.ceil(s - 1 - m), full_lo))
        i_hi = np.where(thin, full_hi, np.minimum(np.floor(s + m), full_hi))
    keep = (thin | inside) & (i_hi >= i_lo)
    tl, j, k, i_lo = tl[keep], j[keep], k[keep], i_lo[keep].astype(np.int64)
    n = i_hi[keep].astype(np.int64) - i_lo + 1
    tids = np.repeat(tl, n)
    starts = np.empty((len(tids), 3), np.int64)
    starts[:, ax] = np.repeat(i_lo, n) + (np.arange(len(tids)) - np.repeat(np.cumsum(n) - n, n))
    starts[:, b] = np.repeat(j, n)
    starts[:, c] = np.repeat(k, n)
    return tids, starts


def _fine_units(V, F, origin, dx, lo, shape, osg, F_or):
    """Material units of the fine layer: one per (fine node, copy). A node is material when its rounded winding number
    is >= 1; regions are material nodes connected over grid edges no triangle cuts; a region gets one copy per
    vertex-connected group of the triangles it faces from the inside where its winding number equals the number of
    groups (an overlap bounded by separate sheets), else one. Copies of one body link across a cut edge unless a
    triangle cutting it bounds the copy. Triangles keep their input row order with orientation sign `osg`; x edges are
    intersected from their end nearer x = 0, so mirrored input gives bit-identical crossings."""
    TV = V[F]
    nT = np.cross(TV[:, 1] - TV[:, 0], TV[:, 2] - TV[:, 0]) * osg[:, None]
    gmin = np.floor((TV.min(1) - origin) / dx).astype(int) - lo
    gmax = np.ceil((TV.max(1) - origin) / dx).astype(int) - lo
    emin = np.ceil((TV.min(1) - origin) / dx).astype(int) - lo - 1
    emax = np.floor((TV.max(1) - origin) / dx).astype(int) - lo
    N = int(np.prod(shape))
    strides = np.array([shape[1] * shape[2], shape[2], 1], np.int64)
    lo_v = np.broadcast_to(np.asarray(lo), (3,))
    cut, recs, tps = [], [], []
    for ax in range(3):
        es = list(shape)
        es[ax] -= 1
        cutax = np.zeros(es, bool)
        tids, starts = _line_edges(TV, gmin, gmax, emin, emax, ax, shape, origin, lo, dx)
        d = np.zeros(3)
        d[ax] = dx
        for s in range(0, len(tids), 1_000_000):
            tt, g = tids[s:s + 1_000_000], starts[s:s + 1_000_000]
            p0 = origin + (g + lo) * dx
            if ax == 0:
                # an x edge [i, i+1] with i + 1 <= 0 is intersected from i + 1 going -x; t is then measured from the high
                # end, and crossings are ordered from the low end as -t
                rev = (g[:, 0] + lo_v[0] + 1) <= 0
                p0 = p0.copy()
                p0[rev, 0] = origin[0] + (g[rev, 0] + lo_v[0] + 1) * dx
                dd = np.zeros((len(g), 3))
                dd[:, 0] = np.where(rev, -dx, dx)
                hit, tpar = _seg_t(p0, dd, TV[tt, 0], TV[tt, 1], TV[tt, 2], EPS)
                tpar = np.where(rev, -tpar, tpar)
            else:
                hit, tpar = _seg_t(p0, d, TV[tt, 0], TV[tt, 1], TV[tt, 2], EPS)
            cutax[tuple(g[hit].T)] = True
            sgn = np.sign(nT[tt, ax]).astype(np.int16)
            recs.append(np.stack([np.full(int(hit.sum()), ax), g[hit] @ strides, tt[hit], sgn[hit]], 1))
            tps.append(tpar[hit])
        cut.append(cutax)
    # generalised winding number (Jacobson et al. 2013; fast evaluation, Barill et al. 2018), rounded
    idx = np.indices(shape).reshape(3, -1).T
    Q = origin + (idx + lo) * dx
    g = np.asarray(igl.fast_winding_number(np.ascontiguousarray(V, float), np.ascontiguousarray(F_or, np.int64),
                                           np.ascontiguousarray(Q, float))).reshape(shape)
    W = np.rint(g).astype(np.int32)
    del idx, Q, g
    cand = W >= 1
    cidx = np.full(N, -1, np.int64)
    cflat = np.flatnonzero(cand.ravel())
    cidx[cflat] = np.arange(len(cflat))
    cidx = cidx.reshape(shape)
    rows, cols = [], []
    for ax in range(3):
        a_sl, b_sl = [slice(None)] * 3, [slice(None)] * 3
        a_sl[ax], b_sl[ax] = slice(0, -1), slice(1, None)
        ga, gb = cidx[tuple(a_sl)], cidx[tuple(b_sl)]
        keep = (ga >= 0) & (gb >= 0) & ~cut[ax]
        rows.append(ga[keep])
        cols.append(gb[keep])
    nc = len(cflat)
    ei, ej = np.concatenate(rows), np.concatenate(cols)
    nreg, reg = connected_components(coo_matrix((np.ones(len(ei), np.int8), (ei, ej)), shape=(nc, nc)), directed=False)

    # hit records per cut edge: (axis, start flat, triangle, sign, t)
    R = np.concatenate(recs)
    Tp = np.concatenate(tps)
    ax_, g_, tri_, sg_ = R[:, 0], R[:, 1], R[:, 2], R[:, 3]
    key = ax_ * N + g_
    o = np.lexsort((Tp, key))
    key, ax_, g_, tri_, sg_, Tp = key[o], ax_[o], g_[o], tri_[o], sg_[o], Tp[o]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], len(key)]
    tmin = np.repeat(Tp[starts], ends - starts)
    tmax = np.repeat(Tp[ends - 1], ends - starts)
    first = Tp <= tmin + 1e-9
    last = Tp >= tmax - 1e-9
    qflat = g_ + strides[ax_]
    cflat_all = cidx.ravel()
    # inner node of a first crossing is the start node when the normal points along +axis; of a last crossing, the end
    inner_node = np.where(first & (sg_ > 0), g_, np.where(last & (sg_ < 0), qflat, -1))
    ok = inner_node >= 0
    ci = np.full(len(ok), -1, np.int64)
    ci[ok] = cflat_all[inner_node[ok]]
    ok &= ci >= 0
    nT = len(F)
    pk1 = np.unique(reg[ci[ok]].astype(np.int64) * nT + tri_[ok])
    pairs = np.stack([pk1 // nT, pk1 % nT], 1)  # (region, inside-facing triangle), sorted
    # groups: (region, triangle) pairs of one region whose triangles share a mesh vertex
    pr = np.repeat(np.arange(len(pairs)), 3)
    pv = F[pairs[:, 1]].ravel()
    pk = np.repeat(pairs[:, 0], 3) * (V.shape[0] + 1) + pv
    o = np.argsort(pk, kind="stable")
    pk, pr = pk[o], pr[o]
    same = pk[1:] == pk[:-1]
    ng, grp = connected_components(coo_matrix((np.ones(int(same.sum())), (pr[:-1][same], pr[1:][same])),
                                              shape=(len(pairs), len(pairs))), directed=False)
    # a region gets one copy per group only where its winding number equals the number of groups (Li & Barbic 2018)
    Wf = W.ravel()
    reg_w = np.zeros(nreg, np.int64)
    wspan = int(Wf[cflat].max()) + 1 if len(cflat) else 1
    rwk, rwn = np.unique(reg.astype(np.int64) * wspan + Wf[cflat], return_counts=True)
    best = {}
    for r_, w_, n_ in zip((rwk // wspan).tolist(), (rwk % wspan).tolist(), rwn.tolist()):
        if n_ > best.get(r_, (0, 0))[0]:
            best[r_] = (n_, w_)
    for r_, (_, w_) in best.items():
        reg_w[r_] = w_
    grk = np.unique(pairs[:, 0] * max(ng, 1) + grp)
    gr = np.stack([grk // max(ng, 1), grk % max(ng, 1)], 1)
    ngrp = np.bincount(gr[:, 0], minlength=nreg)
    split_ok = (ngrp == reg_w) & (reg_w >= 2)
    keep_grp = split_ok[pairs[:, 0]]
    rep = {}
    for r_, k_ in gr.tolist():
        rep.setdefault(r_, k_)
    grp = np.where(keep_grp, grp, np.array([rep[r_] for r_ in pairs[:, 0].tolist()], np.int64))
    _, grp = np.unique(grp, return_inverse=True)
    ng = int(grp.max()) + 1 if len(grp) else 0
    copy_region = np.full(ng, -1, np.int64)
    copy_region[grp] = pairs[:, 0]
    # regions with no inside-facing triangle (thinner than the grid or enclosed) get one copy, linked to nothing
    orphan = np.setdiff1d(np.arange(nreg), copy_region)
    copy_region = np.r_[copy_region, orphan]
    ncopy = len(copy_region)
    tri_copies = defaultdict(set)
    for (_r, t_), c_ in zip(pairs.tolist(), grp.tolist()):
        tri_copies[t_].add(c_)
    # bodies: copies sharing an inside-facing triangle
    bi, bj = [], []
    for cs in tri_copies.values():
        cs = sorted(cs)
        for x in cs[1:]:
            bi.append(cs[0])
            bj.append(x)
    _, body = connected_components(coo_matrix((np.ones(len(bi)), (bi, bj)), shape=(ncopy, ncopy)), directed=False)
    reg_copies = defaultdict(list)
    for c_, r_ in enumerate(copy_region.tolist()):
        reg_copies[r_].append(c_)
    multi = {r_: cs for r_, cs in reg_copies.items() if len(cs) > 1}
    # units: one per (node, copy); regions with one copy keep unit id = candidate id
    unit_node = [np.arange(nc)]
    unit_copy = np.empty(nc, np.int64)
    first_copy = np.array([reg_copies[r_][0] for r_ in range(nreg)], np.int64)
    unit_copy[:] = first_copy[reg]
    extra = {}  # (candidate, copy) -> unit, for the second and later copies
    nxt = nc
    for r_, cs in sorted(multi.items()):
        members = np.flatnonzero(reg == r_)
        for c_ in cs[1:]:
            ids = np.arange(nxt, nxt + len(members))
            unit_node.append(members)
            unit_copy = np.r_[unit_copy, np.full(len(members), c_)]
            for m_, u_ in zip(members.tolist(), ids.tolist()):
                extra[(m_, c_)] = u_
            nxt += len(members)
    unit_node = np.concatenate(unit_node)
    nu = len(unit_node)

    def unit_of(m_, c_):
        return m_ if first_copy[reg[m_]] == c_ else extra[(m_, c_)]
    # unit links: uncut edges inside a region, every copy; cut edges between copies of one body
    UI, UJ = [ei], [ej]
    for r_, cs in multi.items():
        sel = reg[ei] == r_
        for c_ in cs[1:]:
            UI.append(np.array([extra[(m_, c_)] for m_ in ei[sel].tolist()], np.int64))
            UJ.append(np.array([extra[(m_, c_)] for m_ in ej[sel].tolist()], np.int64))
    # Links across a cut edge between regions whose winding numbers differ by one, crossed by one surface patch: the
    # inner copy bounded by that patch ends there, the inner copies not bounded by it continue into the outer region.
    # Every other cut edge links nothing.
    gs, gq = g_[starts], qflat[starts]
    live = (cflat_all[gs] >= 0) & (cflat_all[gq] >= 0) & (np.abs(Wf[gs].astype(np.int64) - Wf[gq]) == 1)
    for s0, e0 in zip(starts[live].tolist(), ends[live].tolist()):
        gp_, gq_ = int(g_[s0]), int(qflat[s0])
        p_, q_ = cflat_all[gp_], cflat_all[gq_]
        tris = sorted(set(tri_[s0:e0].tolist()))
        if len(tris) > 1:
            vs = [set(F[t_].tolist()) for t_ in tris]
            if not all(vs[0] & v_ for v_ in vs[1:]):
                continue
        inner, outer = (p_, q_) if Wf[gp_] > Wf[gq_] else (q_, p_)
        bound = set()
        for t_ in tris:
            bound |= tri_copies.get(t_, set())
        outs = reg_copies[reg[outer]]
        for a_ in reg_copies[reg[inner]]:
            # an overlap region (winding >= 2) left as one copy joins every neighbour; any other copy stops at a sheet
            # that bounds it
            if a_ in bound and (split_ok[reg[inner]] or reg_w[reg[inner]] < 2):
                continue
            for b_ in outs:
                if len(outs) > 1 and body[a_] != body[b_]:
                    continue
                UI.append(np.array([unit_of(inner, a_)]))
                UJ.append(np.array([unit_of(outer, b_)]))
    UI, UJ = np.concatenate(UI), np.concatenate(UJ)
    G = csr_matrix((np.ones(2 * len(UI), np.int8), (np.r_[UI, UJ], np.r_[UJ, UI])), shape=(nu, nu))
    G.sum_duplicates()
    G.data[:] = 1
    imat = np.argwhere(cand)[unit_node] + lo
    gflat = cflat[unit_node]
    return dict(imat=imat, gflat=gflat, G=G, unit_copy=unit_copy, tri_copies=tri_copies, n_units=nu, n_nodes=nc)


# --- the lattice -----------------------------------------------------------------------------------------------------


def _build(V, F, cell, FINE_DIV, tip, welded_mode, progress):
    """One generation at one fine spacing (the S1 reference's `build`). Raises _NoMaterial when a row has no fine
    material near it."""
    nv = len(V)
    A = coo_matrix((np.ones(3 * len(F)), (np.repeat(F[:, 0], 3), F.ravel())), shape=(nv, nv))
    ncomp, vlab = connected_components(A + A.T, directed=False)
    used = np.zeros(nv, bool)
    used[F.ravel()] = True
    # components among face-referenced rows only; an unused row is in no component
    u_lab = np.unique(vlab[used])
    remap = np.full(ncomp, -1, np.int64)
    remap[u_lab] = np.arange(len(u_lab))
    vlab = np.where(used, remap[vlab], -1)
    ncomp = len(u_lab)
    tlab = vlab[F[:, 0]]
    TV = V[F]
    TE1, TE2 = TV[:, 1] - TV[:, 0], TV[:, 2] - TV[:, 0]  # as _seg_hits computes them
    # orientation per component from the volume about its own centroid; triangles keep their row order with a sign
    sv = np.zeros(len(F))
    centroid = []
    for c in range(ncomp):
        sel = tlab == c
        centroid.append(V[used & (vlab == c)].mean(0))
        T_ = TV[sel] - centroid[c]
        sv[sel] = np.einsum("ij,ij->i", T_[:, 0], np.cross(T_[:, 1], T_[:, 2])) / 6
    osg = np.ones(len(F))
    for c in range(ncomp):
        if sv[tlab == c].sum() < 0:
            osg[tlab == c] = -1.0
    F_or = np.where((osg < 0)[:, None], F[:, ::-1], F)
    TVo = V[F_or]
    ue, ecount = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0,
                           return_counts=True)
    be = ue[ecount == 1]  # boundary edges: the rims of holes
    vol = np.einsum("ij,ij->i", TVo[:, 0], np.cross(TVo[:, 1], TVo[:, 2])) / 6
    for c in np.unique(vlab[be[:, 0]]).tolist():  # a holed component's volume about its own centroid, not the origin
        T_ = TVo[tlab == c] - centroid[c]
        vol[tlab == c] = np.einsum("ij,ij->i", T_[:, 0], np.cross(T_[:, 1], T_[:, 2])) / 6
    surf_vol = float(vol.sum())

    def oriented_normals():
        return np.cross(TV[:, 1] - TV[:, 0], TV[:, 2] - TV[:, 0]) * osg[:, None]

    dx, origin, lo, shape = _grid(V, cell, FINE_DIV)
    N = int(np.prod(shape))
    ext = {}
    if progress:
        progress("winding numbers")
    U = _fine_units(V, F, origin, dx, lo, shape, osg, F_or)
    n_mat, imat, G = U["n_units"], U["imat"], U["G"]
    unit_copy, tri_copies = U["unit_copy"], U["tri_copies"]
    gid = np.full(N, -1, np.int64)
    gflat = U["gflat"]
    gid[gflat[:U["n_nodes"]]] = np.arange(U["n_nodes"])
    for u_ in range(U["n_nodes"], n_mat):
        ext.setdefault(int(gflat[u_]), []).append(u_)
    gid = gid.reshape(shape)
    ext_grid = np.zeros(N, bool)
    ext_grid[list(ext)] = True
    ext_grid = ext_grid.reshape(shape)
    gstr = np.array([shape[1] * shape[2], shape[2], 1], np.int64)
    # mirror-invariant order of fine units: |x| index, y, z, side (x < 0 last), then unit id (copy order within a node)
    uo = np.lexsort((np.arange(n_mat), imat[:, 0] < 0, imat[:, 2], imat[:, 1], np.abs(imat[:, 0])))
    urank = np.empty(n_mat, np.int64)
    urank[uo] = np.arange(n_mat)

    def box_units(g0, g1):
        sub = gid[g0[0]:g1[0], g0[1]:g1[1], g0[2]:g1[2]]
        m_ = sub[sub >= 0]
        es = ext_grid[g0[0]:g1[0], g0[1]:g1[1], g0[2]:g1[2]]
        if es.any():
            fl = (np.argwhere(es) + np.asarray(g0)) @ gstr
            m_ = np.concatenate([m_] + [np.array(ext[int(f)], np.int64) for f in fl])
        return m_

    def by_distance(cand, dist):
        return np.lexsort((urank[cand], dist))

    # each row's own sheet, ascending (CSR over rows): the copies its triangles bound; a `bare` row lies on a surface
    # piece none of whose triangles bounds a copy (a sheet with no material of its own)
    tcp = np.array([(t_, c_) for t_, cs in tri_copies.items() for c_ in cs], np.int64).reshape(-1, 2)
    nc_ = int(max(unit_copy.max(initial=0), tcp[:, 1].max(initial=0))) + 1
    rc_ = np.unique(F[tcp[:, 0]].ravel() * nc_ + np.repeat(tcp[:, 1], 3))
    own_copy, own_start = rc_ % nc_, np.searchsorted(rc_ // nc_, np.arange(nv + 1))
    bounds_copy = np.zeros(ncomp, bool)
    bounds_copy[tlab[tcp[:, 0]]] = True
    bare = used & ~bounds_copy[vlab]

    def pref(i, units):
        """0 for units of a copy bounded by a triangle at row i (its own sheet), else 1."""
        return np.where(np.isin(unit_copy[units], own_copy[own_start[i]:own_start[i + 1]]), 0, 1)

    def own_sheet(i, units):
        """Split mode: which units are of row i's own sheet (`pref` 0). A row whose triangles bound no copy has no sheet
        to keep (all of them), unless it is bare (none)."""
        own = own_copy[own_start[i]:own_start[i + 1]]
        if len(own) == 0:
            return np.full(len(units), not bare[i])
        return np.isin(unit_copy[units], own)

    k = FINE_DIV
    Kq = k * SUB
    qmat = imat.astype(np.int64) * SUB

    # --- elements -------------------------------------------------------------------------------------------------
    if progress:
        progress("elements")
    nodeq, nid = [], {}

    def node(q):
        q = tuple(int(x) for x in q)
        i = nid.get(q)
        if i is None:
            i = nid[q] = len(nodeq)
            nodeq.append(q)
        return i

    tets, alive, S, lng, CB = [], [], [], [], []
    edge_tets = defaultdict(set)
    pairs6 = list(itertools.combinations(range(4), 2))

    def edges_of(ids):
        return [(min(ids[i], ids[j]), max(ids[i], ids[j])) for i, j in pairs6]

    def mkey(q):
        return (abs(q[0]), q[1], q[2])

    def longest(ids):
        best = None
        for e in edges_of(ids):
            qa, qb = nodeq[e[0]], nodeq[e[1]]
            ma, mb = mkey(qa), mkey(qb)
            key = (sum((x - y) ** 2 for x, y in zip(qa, qb)), min(ma, mb), max(ma, mb))
            if best is None or key > best[0]:
                best = (key, e)
        return best[1], best[0][0]

    def add(ids, s, cube):
        t = len(tets)
        tets.append(list(ids))
        alive.append(True)
        S.append(s)
        CB.append(cube)
        lng.append(longest(ids))
        for e in edges_of(ids):
            edge_tets[e].add(t)

    def kill(t):
        alive[t] = False
        for e in edges_of(tets[t]):
            edge_tets[e].discard(t)

    # x: a node or row on a cube plane belongs to the cube nearer the midline; on x = 0 to both
    ix = imat[:, 0]
    cx = np.where(ix > 0, (ix - 1) // k, ix // k)
    cub = np.stack([cx, imat[:, 1] // k, imat[:, 2] // k], 1)
    z0 = ix == 0
    cub = np.concatenate([cub, np.stack([np.full(int(z0.sum()), -1), imat[z0, 1] // k, imat[z0, 2] // k], 1)])
    fv = (V - origin) / (k * dx)
    fx = fv[:, 0]
    vcx = np.where(fx > 0, np.ceil(fx) - 1, np.floor(fx)).astype(int)
    vc_ = np.stack([vcx, np.floor(fv[:, 1]).astype(int), np.floor(fv[:, 2]).astype(int)], 1)
    vz = fx == 0
    vc_ = np.concatenate([vc_, np.stack([np.full(int(vz.sum()), -1), np.floor(fv[vz, 1]).astype(int),
                                         np.floor(fv[vz, 2]).astype(int)], 1)])
    cubes = _row_set(cub) | _row_set(vc_)
    perms = list(itertools.permutations(range(3)))
    for c in sorted(cubes):
        c = np.array(c)
        g0 = np.maximum(c * k - lo, 0)
        g1 = (c + 1) * k - lo + 1
        m = box_units(g0, g1)
        fr = imat[m] - c * k
        mir = c[0] < 0  # cubes left of the midline use the mirror image of the cut
        if mir:
            fr = fr.copy()
            fr[:, 0] = k - fr[:, 0]
        for (a, b, cc), off in zip(perms, _KUHN):
            offs = [np.array([1 - o_[0], o_[1], o_[2]]) for o_ in off] if mir else off
            ids = [node((c + o_) * Kq) for o_ in offs]
            inside = (fr[:, a] >= fr[:, b]) & (fr[:, b] >= fr[:, cc])
            add(ids, m[inside], tuple(c.tolist()))

    def split_edge(e):
        a, b = e
        qa, qb = np.array(nodeq[a], np.int64), np.array(nodeq[b], np.int64)
        s2 = qa + qb
        if not (s2 % 2 == 0).all():
            raise AssertionError("midpoint off the integer grid")
        qm = s2 // 2
        m = node(qm)
        for t in sorted(edge_tets[e]):
            ids = tets[t]
            oth = [x for x in ids if x != a and x != b]
            nrm = np.cross(np.array(nodeq[oth[0]], np.int64) - qm, np.array(nodeq[oth[1]], np.int64) - qm)
            side = (qmat[S[t]] - qm) @ nrm
            sa = int(np.sign((qa - qm) @ nrm))
            ca = [m if x == b else x for x in ids]
            cb = [m if x == a else x for x in ids]
            st = S[t]
            kill(t)
            add(ca, st[side * sa >= 0], CB[t])
            add(cb, st[side * sa <= 0], CB[t])

    def refine(t):
        stack = [t]
        while stack:
            s = stack[-1]
            if not alive[s]:
                stack.pop()
                continue
            e = lng[s][0]
            bad = sorted(u for u in edge_tets[e] if lng[u][0] != e)
            if bad:
                stack.append(bad[0])
                continue
            split_edge(e)
            stack.pop()

    pos = np.full(n_mat, -1, np.int64)
    tet_groups = {}  # tet -> its pieces; a tet's material never changes once made

    def groups_of(t):
        s = S[t]
        pos[s] = np.arange(len(s))
        st = G.indptr[s]
        cn = G.indptr[s + 1] - st
        tot = int(cn.sum())
        if tot:
            offs = np.repeat(st - np.concatenate([[0], np.cumsum(cn)[:-1]]), cn) + np.arange(tot)
            cl = pos[G.indices[offs]]
            rl = np.repeat(np.arange(len(s)), cn)
            keep = cl >= 0
            _, lab = connected_components(coo_matrix((np.ones(int(keep.sum())), (rl[keep], cl[keep])),
                                                      shape=(len(s), len(s))), directed=False)
        else:
            lab = np.arange(len(s))
        pos[s] = -1
        order = np.argsort(lab, kind="stable")
        return [grp for grp in np.split(s[order], np.flatnonzero(np.diff(lab[order])) + 1) if len(grp) >= MIN_NODES]

    def pieces():
        P_tet, P_nodes = [], []
        for t in range(len(tets)):
            if not alive[t] or len(S[t]) < MIN_NODES:
                continue
            if t not in tet_groups:
                tet_groups[t] = groups_of(t)
            for grp in tet_groups[t]:
                P_tet.append(t)
                P_nodes.append(grp)
        return P_tet, P_nodes

    def links_of(P_nodes):
        """Pairs (p, q), p < q, of pieces sharing a fine unit, sorted."""
        nP = max(len(P_nodes), 1)
        pid = np.repeat(np.arange(len(P_nodes), dtype=np.int64), [len(x) for x in P_nodes])
        cat = np.concatenate(P_nodes) if P_nodes else np.zeros(0, np.int64)
        order = np.argsort(cat, kind="stable")
        nn, pp = cat[order], pid[order]  # within one unit the pieces ascend (a piece holds a unit once)
        dup = nn[1:] == nn[:-1]
        multi = np.r_[dup, False] | np.r_[False, dup]
        nn, pp = nn[multi], pp[multi]
        keys = []
        for d in range(1, len(nn)):
            same = nn[d:] == nn[:-d]
            if not same.any():
                break
            keys.append(pp[:-d][same] * nP + pp[d:][same])
        key = np.unique(np.concatenate(keys)) if keys else np.zeros(0, np.int64)
        return np.stack([key // nP, key % nP], 1)

    tip_len2 = 3 * ((FINE_DIV // tip) * SUB) ** 2 if tip else None
    # vertex normals; the seam pairs come from the surface alone (split mode)
    fnv = oriented_normals()
    vnv = np.zeros_like(V)
    for j in range(3):
        np.add.at(vnv, F[:, j], fnv)
    vnv /= np.linalg.norm(vnv, axis=1, keepdims=True) + 1e-30
    if welded_mode:  # a welded mesh neither cuts nor marks a seam: no seam search
        gp, gp_region = np.zeros((0, 2), np.int64), np.zeros(0, np.int64)
    else:
        gp, gp_region = _seam_pairs(V, F, vnv, ue, be, vlab, tlab, used, ncomp, cell)
    gap_pairs_rows = gp.copy()
    gap_node = {}

    def side_node(i):
        g = np.round((V[i] - origin) / dx).astype(int) - lo
        for R in (2, 4):
            g0 = np.maximum(g - R, 0)
            cand = box_units(g0, g + R + 1)
            if len(cand) == 0:
                continue
            P = origin + imat[cand] * dx
            beh = (P - V[i]) @ vnv[i] < 0
            if beh.any():
                c2, P2 = cand[beh], P[beh]
                return int(c2[np.lexsort((urank[c2], np.linalg.norm(P2 - V[i], axis=1), pref(i, c2)))[0]])
        return -1
    pairs_nodes = []
    if not welded_mode:
        for a_, b_ in gp.tolist():
            for x in (a_, b_):
                if x not in gap_node:
                    gap_node[x] = side_node(x)
            if gap_node[a_] >= 0 and gap_node[b_] >= 0 and gap_node[a_] != gap_node[b_]:
                pairs_nodes.append((gap_node[a_], gap_node[b_]))
    pairs_nodes = np.array(sorted(set(pairs_nodes)), np.int64).reshape(-1, 2)
    gnodes = np.unique(pairs_nodes)

    def welds_surface(P_tet, P_nodes):
        holder = defaultdict(set)
        pid = np.repeat(np.arange(len(P_nodes)), [len(ns) for ns in P_nodes])
        cat = np.concatenate(P_nodes) if P_nodes else np.zeros(0, np.int64)
        hit = np.isin(cat, gnodes)
        for x, p in zip(cat[hit].tolist(), pid[hit].tolist()):
            holder[x].add(p)
        out = set()
        for a_, b_ in pairs_nodes.tolist():
            both = holder.get(a_, set()) & holder.get(b_, set())
            for p in both:
                t = P_tet[p]
                if lng[t][1] > tip_len2:
                    out.add(t)
        return out
    if progress:
        progress("tips")
    for _ in range(80):
        P_tet, P_nodes = pieces()
        if not tip or welded_mode:
            break
        w = welds_surface(P_tet, P_nodes)
        flagged = sorted(t for t in w if alive[t])
        if not flagged:
            break
        for t in flagged:
            if alive[t]:
                refine(t)
    links = None if welded_mode else links_of(P_nodes)  # the welded lattice joins elements by their nodes instead

    # --- display rows ---------------------------------------------------------------------------------------------
    if progress:
        progress("ownership")
    alive_ids = np.array([t for t in range(len(tets)) if alive[t]])
    geo = origin + np.array(nodeq, float) * (dx / SUB)
    T_alive = np.array([tets[t] for t in alive_ids])
    # mirror-invariant order of tets: their nodes' (|x|, y, z) keys, then the side of the midline
    tkey = [tuple(sorted(mkey(nodeq[i]) for i in tets[t])) + ((1 if CB[t][0] < 0 else 0),) for t in range(len(tets))]
    trank = np.empty(len(tets), np.int64)
    trank[sorted(range(len(tets)), key=lambda t: tkey[t])] = np.arange(len(tets))
    # dense rank without the side: a tet and its mirror image share it (ties between them go to the row's side)
    mk = {key: r for r, key in enumerate(sorted({k_[:-1] for k_ in tkey}))}
    trank_m = np.array([mk[k_[:-1]] for k_ in tkey], np.int64)
    tside = np.array([k_[-1] for k_ in tkey], np.int64)
    vside = (V[:, 0] - origin[0] < 0).astype(np.int64)
    oa = np.argsort(trank[alive_ids], kind="stable")
    where = tetmesh.containing_tets(geo, T_alive[oa], V, tol=1e-9)
    where = np.where(where >= 0, oa[np.maximum(where, 0)], -1)
    if (where < 0).any():
        raise AssertionError(f"{int((where < 0).sum())} surface rows lie in no lattice element")
    vtet = alive_ids[where]
    vn = np.zeros_like(V)
    fn = oriented_normals()
    for j in range(3):
        np.add.at(vn, F[:, j], fn)
    with np.errstate(invalid="ignore", divide="ignore"):
        vn /= np.linalg.norm(vn, axis=1, keepdims=True)
    vn = np.nan_to_num(vn)  # an unused row has no normal: its inner point is itself
    vin = V - 0.05 * vn
    nbr = defaultdict(set)
    vt = defaultdict(list)
    for ti, (a, b, c) in enumerate(F.tolist()):
        nbr[a].update((b, c))
        nbr[b].update((a, c))
        nbr[c].update((a, b))
        for x in (a, b, c):
            vt[x].append(ti)

    def patch(vx, rings):
        ring = {vx}
        for _ in range(rings):
            ring |= {u for w_ in ring for u in nbr[w_]}
        return np.array(sorted({t for w_ in ring for t in vt[w_]}))

    # pieces holding each unit, ascending (CSR over units); a tet's pieces are consecutive in P
    plen = np.array([len(ns) for ns in P_nodes], np.int64)
    cat_all = np.concatenate(P_nodes) if P_nodes else np.zeros(0, np.int64)
    o_ = np.argsort(cat_all, kind="stable")
    pw_p = np.repeat(np.arange(len(P_nodes), dtype=np.int64), plen)[o_]
    pw_start = np.searchsorted(cat_all[o_], np.arange(n_mat + 1))
    has_piece = pw_start[1:] > pw_start[:-1]
    pkey = np.minimum.reduceat(urank[cat_all], np.cumsum(plen) - plen) if len(plen) else np.zeros(0, np.int64)
    element_kept = np.zeros(len(tets), bool)
    element_kept[P_tet] = True
    first_p = {}
    for p, t in enumerate(P_tet):
        first_p.setdefault(t, p)
    tet_units = {}

    def piece_in_tet(t, units):
        """The piece of tet t holding each unit, -1 where none does."""
        if t not in tet_units:
            ps = list(range(first_p[t], first_p[t] + len(tet_groups[t]))) if t in first_p else []
            u = np.concatenate([P_nodes[p] for p in ps]) if ps else np.zeros(0, np.int64)
            pp = np.repeat(np.array(ps, np.int64), [len(P_nodes[p]) for p in ps])
            o = np.argsort(u)
            tet_units[t] = (u[o], pp[o])
        tu, tp = tet_units[t]
        if not len(tu):
            return np.full(len(units), -1, np.int64)
        k = np.minimum(np.searchsorted(tu, units), len(tu) - 1)
        return np.where(tu[k] == units, tp[k], -1)

    def side_units(i, boxes):
        """Fine units near row i on its own side, nearest first; (units, crossing_fallback)."""
        gi = np.round((V[i] - origin) / dx).astype(int) - lo
        hits = cand = None
        for R, rings in boxes:
            g0 = np.maximum(gi - R, 0)
            cand = box_units(g0, gi + R + 1)
            cand = cand[has_piece[cand]]
            if len(cand) == 0:
                continue
            P = origin + imat[cand] * dx
            order = by_distance(cand, np.linalg.norm(P - vin[i], axis=1))
            cand, P = cand[order], P[order]
            pt = patch(i, rings).astype(np.int64)
            if len(pt) == 0:  # a row in no triangle: nearest piece
                valid = cand
                hits = np.zeros(len(cand), int)
            else:
                d = P[:, None, :] - vin[i]
                hits = _seg_hits_from(vin[i], d, TV[pt, 0], TE1[pt], TE2[pt], EPS).sum(axis=1)
                valid = cand[hits == 0]
            pv = pref(i, valid)
            valid = valid[np.argsort(pv, kind="stable")]
            if (pv == 0).any():
                valid = valid[:int((pv == 0).sum())]
            if len(valid):
                return valid, False
        if cand is None or len(cand) == 0:
            return None, False
        ch = cand[np.argsort(hits, kind="stable")]
        pv = pref(i, ch)
        if (pv == 0).any():
            ch = ch[pv == 0]
        return ch, True

    def own_or_chosen(i, t, boxes, hard=False):
        """Split mode: (piece, None) when a unit of side_units(i, boxes)[0] has a piece in tet t (the first such unit),
        else (None, side_units(i, boxes)[0]); the same answer, with segment tests only on the candidates it needs.
        With `hard` only units of the row's own sheet are candidates, in every box (the units may then be none)."""
        gi = np.round((V[i] - origin) / dx).astype(int) - lo
        cand = hits = None
        for R, rings in boxes:
            g0 = np.maximum(gi - R, 0)
            cand = box_units(g0, gi + R + 1)
            cand = cand[has_piece[cand]]
            if len(cand) == 0:
                continue
            P = origin + imat[cand] * dx
            order = by_distance(cand, np.linalg.norm(P - vin[i], axis=1))
            cand, P = cand[order], P[order]
            pt = patch(i, rings).astype(np.int64)
            hits = np.zeros(len(cand), int) if len(pt) == 0 else np.full(len(cand), -1)

            def test(idx, P=P, pt=pt, hits=hits):
                need = idx[hits[idx] < 0]
                if len(need):
                    d = P[need][:, None, :] - vin[i]
                    hits[need] = _seg_hits_from(vin[i], d, TV[pt, 0], TE1[pt], TE2[pt], EPS).sum(axis=1)
            pv = pref(i, cand)
            pin = piece_in_tet(t, cand)
            # side_units keeps the valid units of its own sheets (pref 0) when there are any, else the valid others
            groups = (np.flatnonzero(own_sheet(i, cand)),) if hard else (np.flatnonzero(pv == 0), np.flatnonzero(pv == 1))
            for grp in groups:
                mine = grp[pin[grp] >= 0]
                for head in (mine[:12], mine):  # the nearest first: the first valid one is usually among them
                    test(head)
                    ok = head[hits[head] == 0]
                    if len(ok):
                        return int(pin[ok[0]]), None
                test(grp)
                valid = grp[hits[grp] == 0]
                if len(valid):
                    return None, cand[valid]
        if cand is None or len(cand) == 0:
            return None, None
        ch = cand[np.argsort(hits, kind="stable")]  # every candidate of a group was tested above
        if hard:
            ch = ch[own_sheet(i, ch)]
        else:
            pv = pref(i, ch)
            if (pv == 0).any():
                ch = ch[pv == 0]
        pin = piece_in_tet(t, ch)
        first = np.flatnonzero(pin >= 0)
        return (int(pin[first[0]]), None) if len(first) else (None, ch)

    if not welded_mode:  # (piece, copy) keys of the copies each piece holds (a piece joins a body's copies across a cut)
        piece_copy = np.unique(np.repeat(np.arange(len(P_nodes), dtype=np.int64), plen) * nc_ + unit_copy[cat_all])

    def on_own_sheet(rows, pieces):
        """Split mode, per row and piece: does the piece hold material of the row's own sheet (`own_sheet`)? A row is
        owned only by such a piece."""
        n_ = own_start[rows + 1] - own_start[rows]
        at = np.repeat(own_start[rows], n_) + np.arange(n_.sum()) - np.repeat(np.cumsum(n_) - n_, n_)
        key = np.repeat(pieces, n_) * nc_ + own_copy[at]
        hit = piece_copy[np.minimum(np.searchsorted(piece_copy, key), len(piece_copy) - 1)] == key
        held = np.zeros(len(rows), bool)
        np.logical_or.at(held, np.repeat(np.arange(len(rows)), n_), hit)
        return np.where(n_ > 0, held, ~bare[rows])

    def deepest(i, units, allowed_comp=None, sided=False):
        best = None
        for x in units.tolist():
            for q in pw_p[pw_start[x]:pw_start[x + 1]].tolist():
                if allowed_comp is not None and comp[q] not in allowed_comp:
                    continue
                if sided and not on_own_sheet(np.array([i]), np.array([q]))[0]:
                    continue
                corners = geo[tets[P_tet[q]]]
                depth = float(_barycentric(corners[None], V[i:i + 1])[0].min())
                tq = P_tet[q]
                # copies of one tet tie exactly: then the copy whose material has the smallest canonical unit
                key = (depth, -int(trank_m[tq]), int(tside[tq] == vside[i]), -int(pkey[q]))
                if best is None or key > best[0]:
                    best = (key, q)
        return best

    def owner(i, t, hard=False):
        """Row i's owner piece and whether it is a fallback (not the piece of its own element t); None when, with
        `hard`, material is near the row but none of its own sheet."""
        if welded_mode:
            own, chosen = None, side_units(i, ((3, 2), (3, 1), (6, 1)))[0]
        else:
            own, chosen = own_or_chosen(i, t, ((3, 2), (3, 1), (6, 1)), hard)
        if own is not None:
            return own, False
        if chosen is None:
            raise _NoMaterial(f"surface row {i} has no fine material near it")
        if len(chosen) == 0:
            return None, False
        best = deepest(i, chosen[:20])
        if best is None:
            raise AssertionError(f"surface row {i}: no piece near it")
        return best[1], True

    vpiece = np.full(len(V), -1, np.int64)
    fell_back = np.zeros(len(V), bool)
    comp = None
    for i in range(len(V)):
        t = int(vtet[i])
        if welded_mode and element_kept[t]:
            # side_units returns None exactly when its widest box (6 steps) holds no material in a piece
            gi = np.round((V[i] - origin) / dx).astype(int) - lo
            near = box_units(np.maximum(gi - 6, 0), gi + 7)
            if not has_piece[near].any():
                raise _NoMaterial(f"surface row {i} has no fine material near it")
            vpiece[i] = -2 - t  # owner: its own element (decoded below)
            continue
        vpiece[i], fell_back[i] = owner(i, t)
    if not welded_mode:  # owned only by its own sheet: a row whose owner holds none of it searches that sheet alone
        unowned = []  # rows with material near them but none of their own sheet
        for i in np.flatnonzero(~on_own_sheet(np.arange(len(V)), vpiece)).tolist():
            q, fell_back[i] = owner(i, int(vtet[i]), hard=True)
            if q is None:
                unowned.append(i)
            else:
                vpiece[i] = q
        if unowned:
            raise GenerationError("side_unowned", f"{len(unowned)} surface rows have material near them but none on "
                                  f"their own side of the surface (rows {unowned[:8]}{' ...' if len(unowned) > 8 else ''})",
                                  rows=unowned[:20], count=len(unowned))
    fallback = int(fell_back.sum())

    # --- welded: one element per kept lattice element, one node per lattice node ---------------------------------------
    if welded_mode:
        elems = sorted(set(P_tet))
        eidx = {t: i for i, t in enumerate(elems)}
        # a row whose element is kept is owned by it; a fallback row by the element of its chosen piece
        own_el = np.array([eidx[-2 - p] if p <= -2 else eidx[P_tet[p]] for p in vpiece.tolist()], np.int64)
        Tm = np.array([tets[t] for t in elems], np.int64)
        Mn = csr_matrix((np.ones(4 * len(elems)), (np.repeat(np.arange(len(elems)), 4), Tm.ravel())),
                        shape=(len(elems), len(nodeq)))
        _, ecomp = connected_components((Mn @ Mn.T).tocsr(), directed=False)
        unit_list = [S[t] for t in elems]
        nP = len(elems)
        comp = ecomp
        vown = own_el
    else:
        nP = len(P_tet)
        L = links
        _, comp = connected_components(coo_matrix((np.ones(len(L)), (L[:, 0], L[:, 1])), shape=(nP, nP)), directed=False)
        vown = vpiece
    # --- keep what is connected to the display surface, then node copies ----------------------------------------------
    vc = np.bincount(comp[vown], minlength=comp.max() + 1)
    minrow = np.full(comp.max() + 1, nv, np.int64)
    np.minimum.at(minrow, comp[vown], np.arange(nv))
    order_c = np.lexsort((minrow, -vc))
    main = set(order_c[:ncomp].tolist())
    tiny = [c for c in np.flatnonzero(vc).tolist() if c not in main]
    for i in np.flatnonzero(np.isin(comp[vown], tiny)).tolist():
        best = None
        if not welded_mode:  # a piece of a main component holding material of the row's own sheet
            units, _ = side_units(i, ((8, 1),))
            if units is not None:
                best = deepest(i, units[:40], main, sided=True)
            if best is None:
                gi = np.round((V[i] - origin) / dx).astype(int) - lo
                g0 = np.maximum(gi - 8, 0)
                cand = box_units(g0, gi + 9)
                dist = np.linalg.norm(origin + imat[cand] * dx - V[i], axis=1)
                cand = cand[np.lexsort((urank[cand], dist))][:40]
                best = deepest(i, cand, main, sided=True)
        else:  # nearest element of a main component (by depth), any side: one copy per node
            cand_el = [e for e in range(nP) if comp[e] in main]
            dep = _barycentric(geo[Tm[cand_el]], np.repeat(V[i:i + 1], len(cand_el), 0)).min(1)
            ce = np.array(elems)[cand_el]
            j = int(np.lexsort((tside[ce] != vside[i], trank_m[ce], -dep))[0])
            best = ((float(dep[j]),), cand_el[j])
        if best is not None:
            vown[i] = best[1]
    keep_comp = set(comp[vown].tolist())
    kept = [p for p in range(nP) if comp[p] in keep_comp]
    kept_set = set(kept)
    if welded_mode:
        kept_units = np.unique(np.concatenate([unit_list[p] for p in kept])) if kept else np.zeros(0, np.int64)
        lat_nodes = sorted({g for p in kept for g in tets[elems[p]]})
        nmap = {g: i for i, g in enumerate(lat_nodes)}
        nodes = geo[lat_nodes]
        tets_fe = np.array([[nmap[g] for g in tets[elems[p]]] for p in kept], np.int64)
        fe = {p: i for i, p in enumerate(kept)}
        src_tet = [elems[p] for p in kept]
    else:
        kept_units = np.unique(np.concatenate([P_nodes[p] for p in kept])) if kept else np.zeros(0, np.int64)
        link_of = defaultdict(set)
        for a, b in links.tolist():
            if a in kept_set and b in kept_set:
                link_of[a].add(b)
                link_of[b].add(a)
        node_pieces = defaultdict(list)
        for p in kept:
            for g in tets[P_tet[p]]:
                node_pieces[g].append(p)
        copy_of, xyz = {}, []
        for g in sorted(node_pieces):
            ps = node_pieces[g]
            par = {p: p for p in ps}

            def find(x, par=par):
                while par[x] != x:
                    par[x] = par[par[x]]
                    x = par[x]
                return x
            for p in ps:
                for o_ in link_of[p]:
                    if o_ in par:
                        ra, rb = find(p), find(o_)
                        if ra != rb:
                            par[max(ra, rb)] = min(ra, rb)
            ids = {}
            for p in ps:
                r = find(p)
                if r not in ids:
                    ids[r] = len(xyz)
                    xyz.append(geo[g])
                copy_of[(g, p)] = ids[r]
        nodes = np.array(xyz)
        fe = {p: i for i, p in enumerate(kept)}
        tets_fe = np.array([[copy_of[(g, p)] for g in tets[P_tet[p]]] for p in kept], np.int64)
        src_tet = [P_tet[p] for p in kept]
    # two pieces of one element landing on the same four node copies are the same element twice: keep the first
    _, first, inv_ = np.unique(np.sort(tets_fe, 1), axis=0, return_index=True, return_inverse=True)
    if len(first) < len(tets_fe):
        keep_rows = np.sort(first)
        newid = np.full(len(tets_fe), -1, np.int64)
        newid[keep_rows] = np.arange(len(keep_rows))
        rep = newid[first[inv_.ravel()]]  # every tet -> the kept copy of its node set
        fe = {p: int(rep[i]) for p, i in fe.items()}
        tets_fe = tets_fe[keep_rows]
        src_tet = [src_tet[i] for i in keep_rows]
    flip = tetmesh.signed_volumes(nodes, tets_fe) < 0
    tets_fe[flip] = tets_fe[flip][:, [0, 2, 1, 3]]
    etet = np.array([fe[p] for p in vown.tolist()], np.int64)
    bary = _barycentric(nodes[tets_fe[etet]], V)
    tet_cube = np.array([CB[t] for t in src_tet], np.int64)
    # tips (split mode): the owner tets of accepted gap pairs whose two owner tets still share a node, on the seams that
    # were cut (a region with at least one pair split); a region cut nowhere is locally the welded mesh: no tip, no opening
    core = []
    openings = []
    if not welded_mode and len(gap_pairs_rows):
        ta_, tb_ = etet[gap_pairs_rows[:, 0]], etet[gap_pairs_rows[:, 1]]
        still = np.array([len(set(tets_fe[x].tolist()) & set(tets_fe[y].tolist())) > 0 for x, y in zip(ta_, tb_)], bool)
        cut = np.isin(gp_region, gp_region[~still])
        core = sorted(set(ta_[still & cut].tolist()) | set(tb_[still & cut].tolist()))
        openings = _openings(V, gap_pairs_rows[cut], gp_region[cut], still[cut], ta_[cut], tb_[cut])
    return dict(nodes=nodes, tets=tets_fe, own_tet=etet, own_bary=bary, tip=np.array(core, np.int64),
                tet_cube=tet_cube, origin=origin, surface_mm3=surf_vol, material_mm3=float(len(kept_units) * dx**3),
                fallback_rows=fallback, openings=openings)


def _seam_pairs(V, F, vnv, ue, be, vlab, tlab, used, ncomp, cell):
    """Opening pairs from the surface alone (ADR-64 item 2): rows within GAP_R_MM whose normals `vnv` face each
    other, farther apart along the surface (unique edges, mm) than max(1.5 d, 0.5 d + 3), off the rims of holes;
    kept on a piece of genus >= 1 or in a region (pairs joined through rows or surface edges) with a pair half a
    cell deep. `ue` are the unique surface edges, `be` the boundary ones. Returns (pairs (n, 2), region per pair)."""
    nv = len(V)
    gp = np.array(sorted(cKDTree(V).query_pairs(GAP_R_MM)), np.int64).reshape(-1, 2)
    on_boundary = np.zeros(nv, bool)
    on_boundary[be.ravel()] = True
    if len(gp):
        dd = V[gp[:, 1]] - V[gp[:, 0]]
        eu = np.linalg.norm(dd, axis=1)
        facing = ((np.einsum("ij,ij->i", vnv[gp[:, 0]], dd) > FACING * eu)
                  & (np.einsum("ij,ij->i", vnv[gp[:, 1]], -dd) > FACING * eu))
        gp, eu = gp[facing], eu[facing]
    geod = np.zeros(0)
    deep_mm = cell / 2
    if len(gp):
        SG = _surface_graph(V, F)
        need = np.maximum(1.5 * eu, 0.5 * eu + 3.0)
        limit = max(float(need.max()), cell / 2) + 0.5
        geod = np.full(len(gp), np.inf)
        srcs = np.unique(gp[:, 0])
        for s0 in range(0, len(srcs), 400):
            ch = srcs[s0:s0 + 400]
            D = dijkstra(SG, indices=ch, limit=limit)
            row = np.full(len(V), -1, np.int64)
            row[ch] = np.arange(len(ch))
            sel = np.flatnonzero(row[gp[:, 0]] >= 0)
            geod[sel] = D[row[gp[sel, 0]], gp[sel, 1]]
        far = geod > need
        gp, geod = gp[far], geod[far]
        nb = ~(on_boundary[gp[:, 0]] | on_boundary[gp[:, 1]])  # hole edges are not openings
        gp, geod = gp[nb], geod[nb]
    genus = {}
    nloops = np.zeros(ncomp, int)
    if len(be):
        bv = np.unique(be)
        bix = np.full(len(V), -1, np.int64)
        bix[bv] = np.arange(len(bv))
        _, bl = connected_components(coo_matrix((np.ones(len(be)), (bix[be[:, 0]], bix[be[:, 1]])),
                                                shape=(len(bv), len(bv))), directed=False)
        for loop in np.unique(bl):
            nloops[vlab[bv[bl == loop][0]]] += 1
        # independent boundary cycles = cycle rank E - V + C of the boundary graph
        np.add.at(nloops, vlab[be[:, 0]], 1)
        np.add.at(nloops, vlab[bv], -1)
    for c in range(ncomp):
        chi = int(((vlab == c) & used).sum()) - int((vlab[ue[:, 0]] == c).sum()) + int((tlab == c).sum())
        genus[c] = (2 - chi - nloops[c]) // 2
    gp_region = np.zeros(0, np.int64)
    if len(gp):
        vs = np.unique(gp)
        ix_ = np.full(len(V), -1, np.int64)
        ix_[vs] = np.arange(len(vs))
        e2 = ue[(ix_[ue[:, 0]] >= 0) & (ix_[ue[:, 1]] >= 0)]
        ei = np.concatenate([ix_[gp[:, 0]], ix_[e2[:, 0]]])
        ej = np.concatenate([ix_[gp[:, 1]], ix_[e2[:, 1]]])
        _, rl = connected_components(coo_matrix((np.ones(len(ei)), (ei, ej)), shape=(len(vs), len(vs))), directed=False)
        reg = rl[ix_[gp[:, 0]]]
        deep = np.zeros(rl.max() + 1, bool)
        np.maximum.at(deep, reg, geod >= deep_mm)
        holed = np.array([genus[int(vlab[a_])] >= 1 for a_ in gp[:, 0]], bool)
        keep_gp = holed | deep[reg]
        gp = gp[keep_gp]
        gp_region = reg[keep_gp]
    return gp, gp_region


def _openings(V, pairs, region, still, ta, tb) -> list:
    """Per opening (a kept region of gap pairs with a split pair, in region order): pairs, pairs still welded, the
    length of the split stretch (largest distance between the midpoints of two split pairs, mm) and the welded tip
    elements."""
    out = []
    for r in np.unique(region).tolist():
        sel = region == r
        split_mid = (V[pairs[sel & ~still, 0]] + V[pairs[sel & ~still, 1]]) / 2
        length = 0.0
        for s in range(0, len(split_mid), 1024):
            block = split_mid[s:s + 1024]
            length = max(length, float(np.linalg.norm(block[:, None, :] - split_mid[None, :, :], axis=2).max()))
        welded = set(ta[sel & still].tolist()) | set(tb[sel & still].tolist())
        out.append({"pairs": int(sel.sum()), "welded_pairs": int((sel & still).sum()), "split_length_mm": length,
                    "welded_tets": len(welded)})
    return out
