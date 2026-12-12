"""Helpers of the T-57 S2 tests: synthetic inputs, expected values, an independent document writer and a mirror judge.

Nothing here calls the generator under test except `run` and `mirror_judge` callers. The expected digests come from the
S1 reference runs (fixtures/t57/synth_expected.json); geometry and volumes are recomputed from the input arrays.
"""

import hashlib
import json
from pathlib import Path

import numpy as np

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "t57"
SYNTH = FIXTURES / "synth"
MODES = {"split": True, "welded": False}  # mode name -> split_openings


# --- inputs ------------------------------------------------------------------------------------------------------------


def load_synth(name: str):
    """(vertices_mm (N,3) f8, flat i8, offsets i8, cell_mm) of the committed synthetic shape `syn_<name>.npz`."""
    z = np.load(SYNTH / f"{name}.npz")
    return np.array(z["V"], np.float64), np.array(z["flat"], np.int64), np.array(z["offsets"], np.int64), float(z["cell_mm"])


def faces_of(flat, offsets) -> list[list[int]]:
    return [flat[offsets[i]:offsets[i + 1]].tolist() for i in range(len(offsets) - 1)]


def mirror_x(V):
    """The mirror image of the rows (x -> -x exactly); face rows and corner order are kept, as in the S1 `--mirror` runs."""
    out = np.array(V, np.float64)
    out[:, 0] = -out[:, 0]
    return out


def expected_table() -> dict:
    return json.loads((FIXTURES / "synth_expected.json").read_text(encoding="utf-8"))


def lab_table() -> dict:
    return json.loads((FIXTURES / "lab_reference_digests.json").read_text(encoding="utf-8"))


def gen(V, flat, off, cell, split_openings, **kwargs):
    """tetgen.generate with the material-volume tolerance off. S1's synthetic shapes are small and axis-aligned: 12 of the 28
    shape-mode runs keep 82-105 % of the surface volume, outside the 1 % ADR-64 asks of real tissues (CR-4 in API.md), and their
    reference digests must still be reproduced. Tests of the check itself call tetgen.generate directly."""
    from asrp_core import tetgen

    return tetgen.generate(V, flat, off, cell, split_openings, material_tolerance=None, **kwargs)


_CACHE: dict = {}


def run(name: str, mode: str, mirror: bool = False):
    """generate() on a committed synthetic shape, cached for the process. `name` is `syn_x`."""

    key = (name, mode, mirror)
    if key not in _CACHE:
        V, flat, off, cell = load_synth(name)
        _CACHE[key] = gen(mirror_x(V) if mirror else V, flat, off, cell, MODES[mode])
    return _CACHE[key]


# --- independent geometry ----------------------------------------------------------------------------------------------


def fan_triangles(flat, offsets) -> np.ndarray:
    return np.array([(flat[offsets[i]], flat[offsets[i] + k], flat[offsets[i] + k + 1]) for i in range(len(offsets) - 1)
                     for k in range(1, offsets[i + 1] - offsets[i] - 1)], np.int64).reshape(-1, 3)


def surface_volume(V, flat, offsets) -> float:
    """Signed volume by the divergence theorem over the fan triangles (self-intersections counted by winding)."""
    T = V[fan_triangles(flat, offsets)]
    return float(np.einsum("ij,ij->i", T[:, 0], np.cross(T[:, 1], T[:, 2])).sum() / 6)


def tet_volumes(nodes, tets) -> np.ndarray:
    a, b, c, d = (nodes[tets[:, i]] for i in range(4))
    return np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6


def tet_components(tets) -> np.ndarray:
    """Component label of every tet, tets connected when they share a node (union-find, no scipy)."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for row in tets.tolist():
        for n in row[1:]:
            parent[find(n)] = find(row[0])
    roots = {}
    return np.array([roots.setdefault(find(r[0]), len(roots)) for r in tets.tolist()], np.int64)


def displaced_rows(mesh, node_shift) -> np.ndarray:
    """Positions of all surface rows when node i moves by node_shift[i]: sum_k bary_k (node_k + shift_k)."""
    moved = mesh.nodes + node_shift
    return np.einsum("rk,rkj->rj", mesh.own_bary, moved[mesh.tets[mesh.own_tet]])


def rest_rows(mesh) -> np.ndarray:
    return displaced_rows(mesh, np.zeros_like(mesh.nodes))


# --- digests as REPORT.md section 5 defines them -----------------------------------------------------------------------


def ownership_sha(own_tet, own_bary) -> str:
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(own_tet, "<i8").tobytes())
    h.update(np.ascontiguousarray(own_bary, "<f8").tobytes())
    return h.hexdigest()


def tip_sha(tip_tets) -> str:
    return hashlib.sha256(np.ascontiguousarray(np.unique(tip_tets), "<i8").tobytes()).hexdigest()


def array_digests(mesh) -> dict:
    from asrp_core import tetmesh

    return dict(content_sha256=tetmesh.content_sha256(mesh.nodes, mesh.tets),
                ownership_sha256=ownership_sha(mesh.own_tet, mesh.own_bary), tip_sha256=tip_sha(mesh.tip_tets),
                tets=int(len(mesh.tets)), nodes=int(len(mesh.nodes)), tip_tets=int(len(mesh.tip_tets)))


# --- an independent writer of the `asrp-tetmesh/2` document (the reader's known-good and known-bad inputs) -------------------

KEYS = ("format", "format_version", "kind", "units", "up_axis", "mm_per_scene_unit", "generator", "params", "source",
        "key_sha256", "content_sha256", "ownership_sha256", "openings", "checks", "nodes", "tets", "ownership", "tip_tets")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def key_sha(doc) -> str:
    return hashlib.sha256(canonical({"cell_mm": doc["params"]["cell_mm"], "generator": doc["generator"],
                                     "split_openings": doc["params"]["split_openings"],
                                     "surface_reference_sha256": doc["source"]["surface_reference_sha256"]})).hexdigest()


def seal(doc: dict, which=("content", "ownership", "key")) -> dict:
    """Recompute the stored digests of `doc` in place (best effort: a field a test broke on purpose stays as it was)."""
    from asrp_core import tetmesh

    try:
        if "content" in which:
            doc["content_sha256"] = tetmesh.content_sha256(np.array(doc["nodes"], float), np.array(doc["tets"]).astype("<i8"))
        if "ownership" in which:
            doc["ownership_sha256"] = ownership_sha(np.array(doc["ownership"]["tet"]).astype("<i8"),
                                                    np.array(doc["ownership"]["bary"], float))
        if "key" in which:
            doc["key_sha256"] = key_sha(doc)
    except (ValueError, TypeError, KeyError, OverflowError):
        pass
    return doc


def golden(name: str) -> dict:
    """The committed hand-sealed document `golden_<name>.json` (split: syn_dumbbell_short; welded: syn_planeX_grid)."""
    return json.loads((FIXTURES / f"golden_{name}.json").read_text(encoding="utf-8"))


def to_bytes(doc: dict) -> bytes:
    return (json.dumps(doc, allow_nan=True) + "\n").encode("utf-8")


# --- the mirror judge (S1 check 3, addendum item 6): is B the mirror image of A? -----------------------------------------


def _tags(mesh):
    own = {}
    for r, t in enumerate(mesh.own_tet.tolist()):
        own.setdefault(t, []).append(r)
    tips = set(mesh.tip_tets.tolist())
    return [(tuple(own.get(t, ())), t in tips) for t in range(len(mesh.tets))]


def _u_field(p):
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    return np.stack([0.3 * np.sin(0.11 * y + 0.05 * x) + 0.002 * x * x, 0.2 * np.cos(0.07 * z) + 0.02 * x,
                     0.013 * x * y + 0.01 * x], 1)


def mirror_judge(A, B) -> dict:
    """B was generated from the x-mirror of A's input. Keeps node multiplicity, tet-node incidence (Weisfeiler-Lehman colour
    classes and a node bijection), display-row ownership and barycentric mapping, the tip set, and compares the displayed rows
    under an asymmetric displacement field. A row at x == 0 may take either image. Returns counters and `verdict`."""
    nA, tA = A.nodes, A.tets
    nB = B.nodes.copy()
    nB[:, 0] = -nB[:, 0]
    tB = B.tets
    res = {"nodes": [len(nA), len(nB)], "tets": [len(tA), len(tB)]}
    if len(nA) != len(nB) or len(tA) != len(tB):
        res["verdict"] = "count mismatch"
        return res
    ids: dict = {}

    def cid(x):
        return ids.setdefault(x, len(ids))
    cA = np.array([cid(tuple(p)) for p in nA.tolist()])
    cB = np.array([cid(tuple(p)) for p in nB.tolist()])
    incA, incB = {}, {}
    for inc, T in ((incA, tA), (incB, tB)):
        for t, row in enumerate(T.tolist()):
            for n in row:
                inc.setdefault(n, []).append(t)
    tagA, tagB = _tags(A), _tags(B)
    ncls = -1
    for _ in range(50):
        tcA = [cid(("t",) + tuple(sorted(cA[row].tolist()))) for row in tA]
        tcB = [cid(("t",) + tuple(sorted(cB[row].tolist()))) for row in tB]
        cA = np.array([cid(("n", int(cA[n])) + tuple(sorted(tcA[t] for t in incA[n]))) for n in range(len(nA))])
        cB = np.array([cid(("n", int(cB[n])) + tuple(sorted(tcB[t] for t in incB[n]))) for n in range(len(nB))])
        k = len(set(cA.tolist()) | set(cB.tolist()))
        if k == ncls:
            break
        ncls = k
    clsA, clsB = {}, {}
    for cls, c in ((clsA, cA), (clsB, cB)):
        for n, x in enumerate(c.tolist()):
            cls.setdefault(x, []).append(n)
    if any(len(clsA.get(c, ())) != len(clsB.get(c, ())) for c in set(clsA) | set(clsB)):
        res["verdict"] = "node multiplicity or incidence differs"
        return res
    sigA = {n: tuple(sorted(tagA[t] for t in incA[n])) for n in range(len(nA))}
    sigB = {n: tuple(sorted(tagB[t] for t in incB[n])) for n in range(len(nB))}
    b2a = np.empty(len(nB), np.int64)
    for c, a_list in clsA.items():
        for a, b in zip(sorted(a_list, key=lambda n: (sigA[n], n)), sorted(clsB[c], key=lambda n: (sigB[n], n)), strict=True):
            b2a[b] = a
    setA = {frozenset(r) for r in tA.tolist()}
    mapped = [frozenset(b2a[r].tolist()) for r in tB]
    res["tet_mismatch"] = len(setA ^ set(mapped))
    index = {frozenset(r): i for i, r in enumerate(tA.tolist())}
    oa, ob = A.own_tet, B.own_tet
    rest = rest_rows(A)
    own_bad = on_plane = 0
    bary_max = 0.0
    for r in range(len(oa)):
        if index.get(mapped[ob[r]], -1) != oa[r]:
            if abs(rest[r, 0]) <= 1e-12:
                on_plane += 1
                continue
            own_bad += 1
            continue
        wa = dict(zip(tA[oa[r]].tolist(), A.own_bary[r].tolist(), strict=True))
        wb = dict(zip(b2a[tB[ob[r]]].tolist(), B.own_bary[r].tolist(), strict=True))
        bary_max = max(bary_max, max(abs(wa[n] - wb[n]) for n in wa))
    res.update(owner_mismatch_rows=own_bad, on_plane_rows=on_plane, bary_max_diff=bary_max)
    tipsA = {frozenset(tA[t].tolist()) for t in A.tip_tets}
    tipsB = {mapped[t] for t in B.tip_tets}
    res["tip_mismatch"] = len(tipsA ^ tipsB)
    uB = _u_field(nB)
    uB[:, 0] = -uB[:, 0]
    dA = displaced_rows(A, _u_field(nA))
    dB = displaced_rows(B, uB)
    dB[:, 0] = -dB[:, 0]
    res["displaced_max_diff_mm"] = float(np.abs(dA - dB).max())
    res["min_signed_volume"] = [float(tet_volumes(A.nodes, tA).min()), float(tet_volumes(B.nodes, tB).min())]
    ok = (res["tet_mismatch"] == 0 and own_bad == 0 and bary_max <= 1e-12 and res["tip_mismatch"] == 0
          and res["displaced_max_diff_mm"] <= 1e-9 and min(res["min_signed_volume"]) > 0)
    res["verdict"] = "MIRROR" if ok else "DIFF"
    return res


# --- the seam oracle (ADR-64 item 2, 07 check (d)): which opening pairs, regions, tips and openings a document must hold ------
# Written from the documents, not from tetgen.py: the pair rule in real millimetres on the unique edges of the surface, the regions as
# the docs describe them, and the tip rule of the card-close ruling (DESIGN section 12, H2).

SEAM_RADIUS_MM = 3.0  # two rows closer than this ...
SEAM_FACING = 0.3  # ... whose (outward, area-weighted) normals each point at the other with at least this cosine ...
SEAM_AROUND = (1.5, 0.5, 3.0)  # ... and are farther apart along the surface than max(1.5 d, 0.5 d + 3 mm) (unique edges, real mm)


def seam_pairs(V, flat, offsets, cell_mm):
    """(pairs (n, 2) rows a < b, region label per pair, region_kept per pair, genus of every row's piece) of the seam rule."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components, dijkstra
    from scipy.spatial import cKDTree

    V = np.asarray(V, np.float64)
    T = fan_triangles(flat, offsets)
    n = len(V)
    edges = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    unique, count = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
    used = np.zeros(n, bool)
    used[T.ravel()] = True
    graph = coo_matrix((np.ones(len(unique)), (unique[:, 0], unique[:, 1])), shape=(n, n))
    _, piece = connected_components(graph, directed=False)
    # outward orientation per piece: the sign of its divergence-theorem volume (the lab surfaces and every test surface are closed)
    tri_piece = piece[T[:, 0]]
    cross = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    vol6 = np.einsum("ij,ij->i", V[T[:, 0]], cross)
    sign = np.where(np.bincount(tri_piece, weights=vol6, minlength=piece.max() + 1)[tri_piece] < 0, -1.0, 1.0)
    normal = np.zeros_like(V)
    for k in range(3):
        np.add.at(normal, T[:, k], cross * sign[:, None])
    normal /= np.linalg.norm(normal, axis=1, keepdims=True) + 1e-30
    pairs = np.array(sorted(cKDTree(V).query_pairs(SEAM_RADIUS_MM)), np.int64).reshape(-1, 2)
    d = V[pairs[:, 1]] - V[pairs[:, 0]]
    dist = np.linalg.norm(d, axis=1)
    face = (np.einsum("ij,ij->i", normal[pairs[:, 0]], d) > SEAM_FACING * dist) & (np.einsum("ij,ij->i", normal[pairs[:, 1]], -d) > SEAM_FACING * dist)
    pairs, dist = pairs[face], dist[face]
    k, k2, c = SEAM_AROUND
    need = np.maximum(k * dist, k2 * dist + c)
    weight = np.linalg.norm(V[unique[:, 0]] - V[unique[:, 1]], axis=1)
    adjacency = coo_matrix((np.r_[weight, weight], (np.r_[unique[:, 0], unique[:, 1]], np.r_[unique[:, 1], unique[:, 0]])), shape=(n, n)).tocsr()
    along = np.full(len(pairs), np.inf)
    for first in np.unique(pairs[:, 0]).tolist():
        mine = np.flatnonzero(pairs[:, 0] == first)
        along[mine] = dijkstra(adjacency, indices=first, limit=float(need[mine].max()) + 1)[pairs[mine, 1]]
    far = along > need
    pairs, along = pairs[far], along[far]
    boundary = np.zeros(n, bool)
    boundary[unique[count == 1].ravel()] = True
    inner = ~(boundary[pairs[:, 0]] | boundary[pairs[:, 1]])  # a hole's rim is not an opening
    pairs, along = pairs[inner], along[inner]
    # genus per piece: Euler characteristic of the closed piece (the boundary loops of a holed piece are subtracted)
    rim = unique[count == 1]
    genus = {}
    for p in np.unique(piece[used]).tolist():
        chi = int(((piece == p) & used).sum()) - int((piece[unique[:, 0]] == p).sum()) + int((tri_piece == p).sum())
        loops = 0
        if len(rim):
            sel = rim[piece[rim[:, 0]] == p]
            if len(sel):
                loops = connected_components(coo_matrix((np.ones(len(sel)), (sel[:, 0], sel[:, 1])), shape=(n, n)), directed=False)[0] - (n - len(np.unique(sel)))
        genus[p] = (2 - chi - loops) // 2
    # regions: pairs joined through their rows or through a surface edge between their rows; kept when the piece has a through
    # hole (genus >= 1) or some pair of the region runs half a cell or more along the surface
    rows = np.unique(pairs)
    index = np.full(n, -1, np.int64)
    index[rows] = np.arange(len(rows))
    inside = unique[(index[unique[:, 0]] >= 0) & (index[unique[:, 1]] >= 0)]
    a = np.r_[index[pairs[:, 0]], index[inside[:, 0]]]
    b = np.r_[index[pairs[:, 1]], index[inside[:, 1]]]
    _, label = connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(len(rows), len(rows))), directed=False)
    region = label[index[pairs[:, 0]]] if len(pairs) else np.zeros(0, np.int64)
    deep = {r: bool((along[region == r] >= cell_mm / 2).any()) for r in np.unique(region).tolist()}
    kept = np.array([genus[int(piece[a_])] >= 1 or deep[int(r)] for a_, r in zip(pairs[:, 0], region)], bool)
    return pairs[kept], region[kept], genus


def seam_expectation(V, flat, offsets, cell_mm, tets, own_tet, *, cut_only=True) -> dict:
    """What a document must hold: `tips` (sorted) = the owner tets of still-welded pairs of every region with at least one split
    pair (a pair is split when its two owner tets share no node), and `openings` = one {pairs, welded_pairs, welded_tets,
    split_length_mm} per such region, sorted; `regions` lists every kept region as (pairs, split pairs). `cut_only=False` is the
    rule before the card-close ruling (every kept region marks tips), for tests that show a known-bad rule differs."""
    pairs, region, _ = seam_pairs(V, flat, offsets, cell_mm)
    V = np.asarray(V, np.float64)
    nodes_of = [set(row) for row in np.asarray(tets).tolist()]
    own = np.asarray(own_tet)
    welded = np.array([bool(nodes_of[own[a]] & nodes_of[own[b]]) for a, b in pairs], bool)
    tips, openings, regions = set(), [], []
    for r in np.unique(region).tolist():
        mine = region == r
        regions.append((int(mine.sum()), int((mine & ~welded).sum())))
        if cut_only and not (mine & ~welded).any():
            continue
        owners = {int(own[x]) for a, b in pairs[mine & welded] for x in (a, b)}
        tips |= owners
        mid = (V[pairs[mine & ~welded, 0]] + V[pairs[mine & ~welded, 1]]) / 2
        length = float(np.linalg.norm(mid[:, None] - mid[None], axis=2).max()) if len(mid) else 0.0
        openings.append(dict(pairs=int(mine.sum()), welded_pairs=int((mine & welded).sum()), welded_tets=len(owners), split_length_mm=length))
    openings.sort(key=lambda o: (o["pairs"], o["welded_pairs"], o["welded_tets"]))
    return dict(tips=sorted(tips), openings=openings, regions=sorted(regions))


# --- synthetic surfaces made for S6 (voxel boundaries on per-axis coordinate lists, as S1's synth.py) --------------------------


def voxel_surface(solid, X, Y, Z):
    """Outward quads of the boundary of a boolean voxel grid on the coordinate lists X, Y, Z: (V (n, 3), polygons)."""
    S = np.zeros(tuple(n + 2 for n in solid.shape), bool)
    S[1:-1, 1:-1, 1:-1] = solid
    ids: dict = {}
    quads = []
    for ax in range(3):
        a = np.moveaxis(S, ax, 0)
        others = [d for d in range(3) if d != ax]
        for p, r, q in np.argwhere(a[1:] != a[:-1]).tolist():
            corner = [(p, r - 1, q - 1), (p, r, q - 1), (p, r, q), (p, r - 1, q)]
            full = []
            for c in corner:
                c3 = [0, 0, 0]
                c3[ax], c3[others[0]], c3[others[1]] = c
                full.append(tuple(c3))
            if bool(a[p, r, q]) != ((others[0] - ax) % 3 == 1):
                full = full[::-1]
            quads.append([ids.setdefault(c, len(ids)) for c in full])
    grid = np.array(sorted(ids, key=ids.get), int)
    axes = (np.asarray(X, float), np.asarray(Y, float), np.asarray(Z, float))
    return np.stack([axes[k][grid[:, k]] for k in range(3)], 1), quads


def box_quads(lo, hi):
    """A box as (V (8, 3), six outward quads)."""
    return voxel_surface(np.ones((1, 1, 1), bool), [lo[0], hi[0]], [lo[1], hi[1]], [lo[2], hi[2]])


def join_surfaces(*parts):
    """Several (V, polygons) as one surface: rows and polygons in order, no shared row."""
    rows, polygons, base = [], [], 0
    for V, quads in parts:
        rows.append(V)
        polygons += [[i + base for i in q] for q in quads]
        base += len(V)
    return np.concatenate(rows), polygons


def polygon_arrays(polygons):
    return np.array([i for f in polygons for i in f], np.int64), np.cumsum([0] + [len(f) for f in polygons]).astype(np.int64)


def rotated(V, az, ay, shift):
    ca, sa, cb, sb = np.cos(az), np.sin(az), np.cos(ay), np.sin(ay)
    return V @ (np.array([[cb, 0, sb], [0, 1, 0], [-sb, 0, cb]]) @ np.array([[ca, -sa, 0], [sa, ca, 0], [0, 0, 1]])).T + np.asarray(shift)


def mouth_with_fold():
    """syn_mouth (an 80 x 20 x 16 block with a 1 mm slot through it for x 16..66, genus 1, cell 10, rotated off the grid) with one more
    kept seam region far from the slot: a blind groove 1 mm wide and 4 mm deep in the top face at x 72..73. The groove's walls face each
    other and run far along the surface, but the material under it is one piece, so no pair of it is ever split.
    Returns (V, flat, offsets, cell_mm)."""
    X = [*np.arange(0, 72, 2.0), 72.0, 73.0, *np.arange(74, 81, 2.0)]
    Y = np.arange(0, 21, 2.0)
    Z = np.array([0, 2, 4, 6, 7.5, 8.5, 10, 12, 14, 16.0])
    solid = np.ones((len(X) - 1, len(Y) - 1, len(Z) - 1), bool)
    solid[X.index(16.0):X.index(66.0), :, 4] = False
    solid[X.index(72.0), 2:8, 7:] = False
    V, quads = voxel_surface(solid, X, Y, Z)
    return (rotated(V, 0.07, 0.04, (-33.3, 1.7, -2.9)), *polygon_arrays(quads), 10.0)


def thin_plate_on_block(thickness=0.2):
    """A 20 x 20 x 6 block and, on its top face, a separate 11 x 11 plate `thickness` thick (rows 8..15). The fine layer's z planes
    (from the block's bottom, spacing 10/24 mm) are at 5.8333 and 6.25: a plate of 0.2 mm holds no fine node, so no material of its own.
    Returns (V, flat, offsets, cell_mm, plate_rows)."""
    block = box_quads((0.1, 0.0, 0.0), (20.1, 20.0, 6.0))
    plate = box_quads((3.1, 3.0, 6.0), (14.1, 14.0, 6.0 + thickness))
    V, polygons = join_surfaces(block, plate)
    return (V, *polygon_arrays(polygons), 10.0, np.arange(len(block[0]), len(V)))


def flange_beside_body():
    """One body with a 0.2 mm flange (no fine node of its own, tessellated at 0.25 mm) reaching 2.4 mm out from a thick root, and a
    separate block whose top face lies 0.01 mm above a fine plane under the flange: the flange rows are nearer to the block's material
    than to their own. Returns (V, flat, offsets, cell_mm)."""
    X = np.r_[[0, 2.5, 5.0], 5.0 + 0.25 * np.arange(1, 11)] + 0.1
    Y = np.arange(0, 12.0001, 0.25)
    solid = np.zeros((len(X) - 1, len(Y) - 1, 3), bool)
    solid[0:2, :, :] = True
    solid[2:, :, 0] = True
    body = voxel_surface(solid, X, Y, [5.843, 6.043, 9.0, 12.0])
    block = box_quads((-2.9, -3.0, 0.0), (12.1, 15.0, 5.843))
    V, polygons = join_surfaces(body, block)
    return (V, *polygon_arrays(polygons), 10.0)


def thin_neck_dumbbell():
    """Two 30 x 20 x 20 blocks joined by a 4 mm neck 0.2 mm thick, rotated off the grid: at the base fine spacing (10/24 mm) the neck
    has no fine node and the surface neighbours along it are split; one halving mends it and the material stays within 1 % of the
    surface volume (found by search, see API_S6.md). Returns (V, flat, offsets, cell_mm)."""
    X = np.array([0, 15, 30, 34, 49, 64.0])
    Y = np.array([0, 6, 14, 20.0])
    Z = np.array([0, 9.9, 10.1, 20.0])
    solid = np.zeros((5, 3, 3), bool)
    solid[0:2], solid[3:5], solid[2, 1, 1] = True, True, True
    V, quads = voxel_surface(solid, X, Y, Z)
    return (rotated(V, 0.11, 0.02, (-41.1, 0.6, 3.3)), *polygon_arrays(quads), 10.0)


def long_box(length_mm=60.0):
    """A closed box 10 mm square and `length_mm` long whose only rows are its eight corners (so its surface edges are very long)."""
    V, quads = box_quads((0.3, 0.3, 0.3), (0.3 + length_mm, 10.3, 10.3))
    return (V, *polygon_arrays(quads), 10.0)


def piece_of_rows(n_rows, flat, offsets) -> np.ndarray:
    """Surface piece of every row (polygons joined through shared rows), -1 for a row no polygon uses."""
    parent = list(range(n_rows))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(len(offsets) - 1):
        corners = flat[offsets[i]:offsets[i + 1]].tolist()
        for c in corners[1:]:
            parent[find(c)] = find(corners[0])
    used = np.zeros(n_rows, bool)
    used[flat] = True
    roots = {}
    return np.array([roots.setdefault(find(r), len(roots)) if used[r] else -1 for r in range(n_rows)], np.int64)


def assert_rows_on_their_own_sheet(mesh, V, flat, offsets):
    """Acceptance 7 for any number of sheets, anchored on the surface alone: a piece's host is the node-connected tet component that owns
    most of its rows (the lattice tets of two bodies overlap in space, so a point cannot name the host). Every row of the piece must be
    owned by that component, the pieces' components must differ, and moving the nodes of one component by 2 mm along x moves exactly the
    rows of its piece, by 2 mm, and no row of another piece."""
    piece = piece_of_rows(len(V), flat, offsets)
    comp = tet_components(mesh.tets)
    mine = comp[mesh.own_tet]
    hosts = [int(np.bincount(mine[piece == k]).argmax()) for k in range(piece.max() + 1)]
    assert len(set(hosts)) == len(hosts), hosts
    for k, host in enumerate(hosts):
        assert (mine[piece == k] == host).all(), f"{int((mine[piece == k] != host).sum())} rows of piece {k} are owned by tets of another sheet"
    base = rest_rows(mesh)
    for k, host in enumerate(hosts):
        shift = np.zeros_like(mesh.nodes)
        shift[np.unique(mesh.tets[comp == host])] = [2.0, 0.0, 0.0]
        moved = displaced_rows(mesh, shift) - base
        assert np.abs(moved[piece == k] - [2.0, 0.0, 0.0]).max() <= 1e-9
        assert np.abs(moved[(piece >= 0) & (piece != k)]).max() <= 1e-9
