"""Helpers of tests/test_t57_real.py: independent measurements on the stored meshes of the lab's 41 tissues.

Nothing here reads the product's own `checks`. The eye-corner measure is the S1 spike's (spike/cc_lattice/t57/eyes_check4.py,
an independent implementation of E-25's pair rule), rewritten to read arrays instead of spike run folders; the pieces, the
refined set and the volume ratios are recomputed from nodes, tets and the stored surface.
"""

import numpy as np
import t57_support as s

EYE_RADIUS_MM = 12.0  # E-25 item 5: pairs across the fissure closer than this


def surface_pieces(flat, offsets) -> int:
    """Connected pieces of a polygon surface, faces joined by shared vertex indices."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(len(offsets) - 1):
        corners = flat[offsets[i]:offsets[i + 1]].tolist()
        for c in corners[1:]:
            parent[find(c)] = find(corners[0])
    return len({find(x) for x in list(parent)})


def tip_cell_mm(cell_mm: float, target_mm: float = 3.2) -> float:
    """cell / 2^k with the smallest k whose result is at most the 3.2 mm tip target (REPORT.md rule 4)."""
    out = cell_mm
    while out > target_mm * (1 + 1e-3):
        out /= 2
    return out


def is_refined(nodes, tets, cell_mm: float) -> bool:
    """Some element is less than half of a whole lattice tetrahedron (a cube cell holds six of volume cell^3/6)."""
    return bool(s.tet_volumes(nodes, tets).min() < 0.5 * cell_mm ** 3 / 6)


def tet_volume_ratio(nodes, tets, V, flat, offsets) -> float:
    return float(s.tet_volumes(nodes, tets).sum() / s.surface_volume(V, flat, offsets))


def surface_neighbour_hops(tets, own_tet, V, flat, offsets) -> int:
    """Most tet-graph hops (tets joined by a shared node) between the owner tets of two ends of one surface edge."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    n = len(tets)
    node_tets = {}
    for t, row in enumerate(tets.tolist()):
        for k in row:
            node_tets.setdefault(k, []).append(t)
    rows, cols = [], []
    for members in node_tets.values():
        for a in members:
            for b in members:
                if a != b:
                    rows.append(a)
                    cols.append(b)
    graph = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n)).tocsr()
    edges = set()
    for i in range(len(offsets) - 1):
        c = flat[offsets[i]:offsets[i + 1]].tolist()
        edges.update((min(a, b), max(a, b)) for a, b in zip(c, c[1:] + c[:1]))
    pairs = np.unique(np.sort(np.array([(own_tet[a], own_tet[b]) for a, b in edges]), axis=1), axis=0)
    srcs = np.unique(pairs[:, 0])
    dist = dijkstra(graph, unweighted=True, indices=srcs)
    row = {int(t): i for i, t in enumerate(srcs)}
    return int(max(dist[row[int(a)], int(b)] for a, b in pairs))


def eye_fissure_pairs(V, flat, offsets):
    """Pairs of rows across the lid fissure: closer than 12 mm, facing each other, and farther apart along the surface than
    max(1.5 d, 0.5 d + 3) mm (unique surface edges, real mm: the rule of ADR-64 item 2)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    from scipy.spatial import cKDTree

    from asrp_core.asset import coords

    F = np.asarray(coords.triangulate([flat[offsets[i]:offsets[i + 1]].tolist() for i in range(len(offsets) - 1)]))
    TV = V[F]
    fnv = np.cross(TV[:, 1] - TV[:, 0], TV[:, 2] - TV[:, 0])
    if np.einsum("ij,ij->i", TV[:, 0], fnv).sum() < 0:
        fnv = -fnv
    vnv = np.zeros_like(V)
    for j in range(3):
        np.add.at(vnv, F[:, j], fnv)
    vnv /= np.linalg.norm(vnv, axis=1, keepdims=True) + 1e-30
    gp = np.array(sorted(cKDTree(V).query_pairs(EYE_RADIUS_MM)), np.int64).reshape(-1, 2)
    dd = V[gp[:, 1]] - V[gp[:, 0]]
    eu = np.linalg.norm(dd, axis=1)
    facing = (np.einsum("ij,ij->i", vnv[gp[:, 0]], dd) > 0.3 * eu) & (np.einsum("ij,ij->i", vnv[gp[:, 1]], -dd) > 0.3 * eu)
    gp, eu = gp[facing], eu[facing]
    Es = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    Es = np.unique(np.sort(Es, axis=1), axis=0)
    wl = np.linalg.norm(V[Es[:, 0]] - V[Es[:, 1]], axis=1)
    graph = coo_matrix((np.concatenate([wl, wl]), (np.concatenate([Es[:, 0], Es[:, 1]]), np.concatenate([Es[:, 1], Es[:, 0]]))),
                       shape=(len(V), len(V))).tocsr()
    need = np.maximum(1.5 * eu, 0.5 * eu + 3.0)
    geod = np.full(len(gp), np.inf)
    srcs = np.unique(gp[:, 0])
    for s0 in range(0, len(srcs), 400):
        chunk = srcs[s0:s0 + 400]
        D = dijkstra(graph, indices=chunk, limit=float(need.max()) + 1)
        row = np.full(len(V), -1, np.int64)
        row[chunk] = np.arange(len(chunk))
        sel = np.flatnonzero(row[gp[:, 0]] >= 0)
        geod[sel] = D[row[gp[sel, 0]], gp[sel, 1]]
    return gp[geod > need], Es


def eye_corner_welded_mm(V, flat, offsets, tets, own_tet) -> dict:
    """{"inner": {"farthest_mm", "share10_mm"}, "outer": {...}} for one eye tissue, as S1's eyes_check4.py measures it.

    Surface pairs across the lid fissure (`eye_fissure_pairs`) form a few regions;
    the two big ones are the inner and the outer half of the fissure. A pair is welded when the owner tets of its two rows share a
    node. From the corner end of each region: (farthest_mm) the distance to the farthest welded pair, and (share10_mm) the
    run of 1 mm bins from the corner whose welded share is at least 10 %.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    gp, Es = eye_fissure_pairs(V, flat, offsets)
    vs = np.unique(gp)
    ix = np.full(len(V), -1, np.int64)
    ix[vs] = np.arange(len(vs))
    ue = np.unique(np.sort(Es, axis=1), axis=0)
    e2 = ue[(ix[ue[:, 0]] >= 0) & (ix[ue[:, 1]] >= 0)]
    rows_ = np.concatenate([ix[gp[:, 0]], ix[e2[:, 0]]])
    cols_ = np.concatenate([ix[gp[:, 1]], ix[e2[:, 1]]])
    _, labels = connected_components(coo_matrix((np.ones(len(rows_)), (rows_, cols_)), shape=(len(vs), len(vs))), directed=False)
    region = labels[ix[gp[:, 0]]]
    welded = np.array([len(set(tets[own_tet[a]].tolist()) & set(tets[own_tet[b]].tolist())) > 0 for a, b in gp])
    big = [r for r in np.unique(region) if (region == r).sum() >= 1000]  # the fissure: an inner and an outer region
    ax_all = np.abs((V[gp[:, 0], 0] + V[gp[:, 1], 0]) / 2)
    big.sort(key=lambda r: ax_all[region == r].mean())
    out = {}
    for name, r, sign in (("inner", big[0], 1), ("outer", big[-1], -1)):
        k = region == r
        ax, w = ax_all[k], welded[k]
        end_x = ax.min() if sign > 0 else ax.max()
        d = (ax - end_x) * sign
        farthest = float(d[w].max()) if w.any() else 0.0
        bins = np.floor(d).astype(int)
        run = 0.0
        for i in range(bins.max() + 1):
            m = bins == i
            if m.any() and w[m].mean() < 0.10:
                break
            run = i + 1.0
        out[name] = dict(farthest_mm=round(farthest, 2), share10_mm=run)
    return out
