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
