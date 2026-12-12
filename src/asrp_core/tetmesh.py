"""Fill a closed surface with tetrahedra for FEBio, check the result, and keep it on disk.

Ziva tet-meshes the lips itself and keeps only the size (`tetSz`), so we do it here (docs/13
E-02). The tool is fTetWild, through `pytetwild`: the lip mesh intersects itself where the upper
and lower lips fold into each other at the mouth corners (docs/05 pit 9), and fTetWild takes the
solid the surface encloses instead of refusing it, as TetGen does.

fTetWild gives a different mesh on every run, even single-threaded with the same input (docs/05
pit 12), so the mesh is generated once, explicitly (`tools/build_tetmesh.py`), written to
`data/tetmesh/` and read back with `load`, which checks its hash. Nothing regenerates it behind
the caller's back (requirement R-06: same input, same result).

A second kind of mesh, the regular lattice (`lattice_tetrahedralize`, ADR-44), is made without
fTetWild: axis-aligned cubes, 6 tets each, welded nodes. It is deterministic. It does not keep the
upper and lower lip apart, which is on purpose (see there), so it has its own checks
(`check_lattice`), and a file says which kind it is in its `kind` field (`mesh_kind`).

Everything is in mm, Z up, the units and axes the rest of the core uses.
"""

# annotations are not evaluated at class creation: `float | None` in a dataclass is a TypeError on Python 3.9 (Maya 2023)
from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

FORMAT = "asrp-tetmesh"
FORMAT_VERSION = 1

# Each tet's faces, as the corner they are opposite, wound so that they point outward when the
# tet is positively oriented. Used for the boundary and for dihedral angles.
_OPPOSITE_FACES = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))


@dataclass
class TetMesh:
    nodes: np.ndarray  # (n, 3) float, mm
    tets: np.ndarray  # (m, 4) int, 0-based, positively oriented (FEBio's tet4 order)


@dataclass
class Quality:
    nodes: int
    tets: int
    volume_mm3: float
    min_tet_volume_mm3: float
    min_dihedral_deg: float
    median_edge_mm: float


def tetrahedralize(
    vertices_mm, triangles, edge_mm: float, envelope_mm: float, num_threads: int = 0
) -> TetMesh:
    """Tet-mesh the solid a closed triangle surface encloses.

    edge_mm is the target tet edge length; envelope_mm is how far the mesh boundary may stray from
    the input surface. The envelope, not the edge, decides how closely the mesh follows the
    surface, and so whether two parts of the surface closer than about twice the envelope stay
    apart (docs/05 pit 10). The result is not reproducible (pit 12): save it, don't regenerate it.
    """
    vertices = np.asarray(vertices_mm, dtype=np.float64)
    faces = np.asarray(triangles, dtype=np.int32)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or faces.ndim != 2 or faces.shape[1] != 3:
        raise ValueError("expected vertices as (n, 3) and triangles as (m, 3); split quads first")
    if edge_mm <= 0 or envelope_mm <= 0:
        raise ValueError(f"edge length and envelope must be positive, got {edge_mm} and {envelope_mm} mm")
    # Imported here, not at the top: reading a saved mesh (`load`) must not pull in fTetWild, and
    # only tools/build_tetmesh.py and the tests ever generate one.
    import pytetwild

    # pytetwild takes the envelope relative to the bounding-box diagonal.
    diagonal = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
    # fTetWild writes __tracked_surface.stl into the working directory, quiet or not; keep it out
    # of the repo and the run folder.
    with tempfile.TemporaryDirectory() as scratch, contextlib.chdir(scratch):
        nodes, tets = pytetwild.tetrahedralize(
            vertices,
            faces,
            edge_length_abs=edge_mm,
            epsilon=envelope_mm / diagonal,
            num_threads=num_threads,
            quiet=True,
        )
    tets = np.array(tets, dtype=np.int64)
    # fTetWild writes every tet with negative volume; FEBio wants positive. Swapping two corners
    # flips one tet, so do it per tet rather than assuming the whole mesh is reversed.
    flip = signed_volumes(nodes, tets) < 0
    tets[flip] = tets[flip][:, [0, 2, 1, 3]]
    return TetMesh(np.asarray(nodes, dtype=np.float64), tets)


# --- measures -------------------------------------------------------------------------------


def signed_volumes(nodes, tets) -> np.ndarray:
    a, b, c, d = (nodes[tets[:, i]] for i in range(4))
    return np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6


def min_dihedral_deg(nodes, tets) -> np.ndarray:
    """Smallest dihedral angle of each tet. A flattened tet has one near 0."""
    normals = []
    for face in _OPPOSITE_FACES:
        a, b, c = (nodes[tets[:, k]] for k in face)
        n = np.cross(b - a, c - a)
        normals.append(n / np.linalg.norm(n, axis=1, keepdims=True))
    smallest = np.full(len(tets), 180.0)
    for i in range(4):
        for j in range(i + 1, 4):
            # Outward normals: the angle between two faces is 180 degrees minus the angle between
            # their normals.
            cos = np.clip(np.einsum("ij,ij->i", normals[i], normals[j]), -1.0, 1.0)
            smallest = np.minimum(smallest, 180.0 - np.degrees(np.arccos(cos)))
    return smallest


def quality(mesh: TetMesh) -> Quality:
    volumes = signed_volumes(mesh.nodes, mesh.tets)
    pairs = [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]
    edges = np.concatenate(
        [np.linalg.norm(mesh.nodes[mesh.tets[:, i]] - mesh.nodes[mesh.tets[:, j]], axis=1) for i, j in pairs]
    )
    return Quality(
        nodes=len(mesh.nodes),
        tets=len(mesh.tets),
        volume_mm3=float(volumes.sum()),
        min_tet_volume_mm3=float(volumes.min()),
        min_dihedral_deg=float(min_dihedral_deg(mesh.nodes, mesh.tets).min()),
        median_edge_mm=float(np.median(edges)),
    )


def surface_volume(vertices, triangles) -> float:
    """Volume a closed, outward-wound triangle surface encloses (divergence theorem)."""
    v = np.asarray(vertices, dtype=np.float64)
    t = np.asarray(triangles)
    return float(np.einsum("ij,ij->i", v[t[:, 0]], np.cross(v[t[:, 1]], v[t[:, 2]])).sum() / 6)


# --- topology -------------------------------------------------------------------------------


class _Sets:
    """Union-find over 0..n-1."""

    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)

    def count(self) -> int:
        return len({self.find(a) for a in range(len(self.parent))})


def _join_shared(cells: np.ndarray, facets: tuple[tuple[int, ...], ...], keep=None) -> _Sets:
    """Union cells that share a facet (a sorted tuple of node ids); keep(facet nodes) filters."""
    sets = _Sets(len(cells))
    keys = np.concatenate([np.sort(cells[:, list(f)], axis=1) for f in facets])
    owner = np.tile(np.arange(len(cells)), len(facets))
    if keep is not None:
        mask = keep(keys)
        keys, owner = keys[mask], owner[mask]
    if len(keys) == 0:
        return sets
    _, group = np.unique(keys, axis=0, return_inverse=True)
    order = np.argsort(group, kind="stable")
    g, o = group[order], owner[order]
    for k in np.nonzero(g[1:] == g[:-1])[0]:
        sets.union(int(o[k]), int(o[k + 1]))
    return sets


def boundary_faces(tets) -> np.ndarray:
    """Faces that belong to exactly one tet, wound outward."""
    return boundary_faces_and_tets(tets)[0]


def boundary_faces_and_tets(tets) -> tuple[np.ndarray, np.ndarray]:
    """Faces that belong to exactly one tet, wound outward, and the index of that tet."""
    tets = np.asarray(tets)
    faces = np.concatenate([tets[:, list(f)] for f in _OPPOSITE_FACES])
    owner = np.tile(np.arange(len(tets)), len(_OPPOSITE_FACES))
    _, inverse, counts = np.unique(np.sort(faces, axis=1), axis=0, return_inverse=True, return_counts=True)
    keep = counts[inverse.ravel()] == 1
    return faces[keep], owner[keep]


def tet_components(tets) -> int:
    """How many pieces the tets make, counting two tets as joined only through a shared face."""
    return _join_shared(np.asarray(tets), ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))).count()


@dataclass
class Topology:
    components: int  # pieces of the solid (face-connected tets)
    nonmanifold_edges: int  # boundary edges not shared by exactly two boundary faces
    nonmanifold_vertices: int  # boundary vertices whose faces do not form one fan
    boundary_components: int
    boundary_genus: int  # total genus of the boundary surface(s); a ring is 1


def surface_topology(triangles) -> tuple[int, int, int, int]:
    """(non-manifold edges, non-manifold vertices, components, genus) of a triangle surface."""
    tri = np.asarray(triangles)
    edges = np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
    unique_edges, edge_counts = np.unique(edges, axis=0, return_counts=True)
    bad_edges = int((edge_counts != 2).sum())
    # A vertex is manifold when its triangles form a single fan: joined through edges at the vertex.
    corners = np.concatenate([tri[:, 0], tri[:, 1], tri[:, 2]])
    owners = np.tile(np.arange(len(tri)), 3)
    order = np.argsort(corners, kind="stable")
    corners, owners = corners[order], owners[order]
    starts = np.r_[0, np.nonzero(corners[1:] != corners[:-1])[0] + 1, len(corners)]
    bad_vertices = 0
    for s, e in zip(starts[:-1], starts[1:]):
        fan = tri[owners[s:e]]
        v = corners[s]
        # Each triangle at v has two edges through v, named by the other end.
        others = [tuple(int(x) for x in row if x != v) for row in fan]
        sets = _Sets(len(fan))
        first: dict[int, int] = {}
        for i, pair in enumerate(others):
            for w in pair:
                if w in first:
                    sets.union(i, first[w])
                else:
                    first[w] = i
        bad_vertices += sets.count() != 1
    pieces = _join_shared(tri, ((0, 1), (1, 2), (0, 2))).count()
    vertices = len(np.unique(tri))
    euler = vertices - len(unique_edges) + len(tri)
    genus = (2 * pieces - euler) // 2
    return int(bad_edges), int(bad_vertices), int(pieces), int(genus)


def topology(mesh: TetMesh) -> Topology:
    bad_edges, bad_vertices, pieces, genus = surface_topology(boundary_faces(mesh.tets))
    return Topology(tet_components(mesh.tets), bad_edges, bad_vertices, pieces, genus)


# --- upper and lower lip apart ----------------------------------------------------------------


def slice_pieces(points, cells, x0: float) -> int:
    """How many pieces the cells cut by the plane x = x0 make.

    Two cut cells are in the same piece when they share a facet (an edge for triangles, a face
    for tets) that the plane also cuts. Away from the mouth corners a slice through the lip ring
    gives two pieces, upper and lower lip; where they are welded together it gives one.
    """
    points = np.asarray(points)
    cells = np.asarray(cells)
    xs = points[cells][:, :, 0]
    cut = cells[(xs.min(axis=1) < x0) & (xs.max(axis=1) > x0)]
    if len(cut) == 0:
        return 0
    n = cells.shape[1]
    facets = tuple(tuple(i for i in range(n) if i != skip) for skip in range(n))

    def crossed(keys):
        fx = points[keys][:, :, 0]
        return (fx.min(axis=1) < x0) & (fx.max(axis=1) > x0)

    return _join_shared(cut, facets, crossed).count()


def _cross_section(points, triangles, x0: float):
    """The segments (k, 2, 2), in (y, z), where x = x0 cuts the triangles, and each one's piece."""
    xs = points[triangles][:, :, 0]
    cut = triangles[(xs.min(axis=1) < x0) & (xs.max(axis=1) > x0)]
    ends = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        pa, pb = points[cut[:, a]], points[cut[:, b]]
        s = (x0 - pa[:, 0]) / np.where(pa[:, 0] == pb[:, 0], 1.0, pb[:, 0] - pa[:, 0])
        hit = (pa[:, 0] - x0) * (pb[:, 0] - x0) < 0
        ends.append((hit, (pa + s[:, None] * (pb - pa))[:, 1:]))
    # A triangle the plane cuts (missing its vertices) crosses exactly two of its edges.
    hits = np.stack([h for h, _ in ends], axis=1)
    pts = np.stack([p for _, p in ends], axis=1)
    segments = np.stack([pts[i][hits[i]] for i in range(len(cut))]) if len(cut) else np.zeros((0, 2, 2))

    def crossed(keys):
        fx = points[keys][:, :, 0]
        return (fx.min(axis=1) < x0) & (fx.max(axis=1) > x0)

    sets = _join_shared(cut, ((0, 1), (1, 2), (0, 2)), crossed)
    return segments, np.array([sets.find(i) for i in range(len(cut))])


def _segments_cross(a, b) -> np.ndarray:
    """(len a, len b) whether 2D segments a[i] and b[j] intersect."""
    p, r = a[:, None, 0], a[:, None, 1] - a[:, None, 0]
    q, s = b[None, :, 0], b[None, :, 1] - b[None, :, 0]

    def cross(u, v):
        return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]

    den = cross(r, s)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = cross(q - p, s) / den
        u = cross(q - p, r) / den
    return (den != 0) & (t >= 0) & (t <= 1) & (u >= 0) & (u <= 1)


APART, CROSSING, JOINED = 2, 1, 0  # what a slice of the lips shows


def surface_slice_state(points, triangles, x0: float) -> int:
    """APART when the slice x = x0 of a surface has two or more pieces that do not cross each
    other; CROSSING when it has two or more but they pass through each other; else JOINED.

    The lip surface intersects itself at the mouth corners (docs/05 pit 9): there the upper and
    lower lip are two pieces of the slice but pass through each other, so they are not apart and
    no tet mesh can keep them apart.
    """
    segments, labels = _cross_section(np.asarray(points), np.asarray(triangles), x0)
    if len(set(labels.tolist())) < 2:
        return JOINED
    hits = _segments_cross(segments, segments) & (labels[:, None] != labels[None, :])
    return CROSSING if hits.any() else APART


def surface_apart(points, triangles, x0: float) -> bool:
    return surface_slice_state(points, triangles, x0) == APART


@dataclass
class Separation:
    """Where along x the upper and lower lips are apart, as slices with two or more pieces."""

    start_mm: float  # first slice of the run of separated slices around the centre
    end_mm: float
    width_mm: float
    pockets: int  # runs of crossing slices with separated slices on both sides (surfaces only)


def separation(points, cells, xs) -> Separation:
    """The run of consecutive slices x in xs, through the middle of xs, where the lips are apart.

    For tets, apart means the slice cuts two or more pieces. For a triangle surface it also means
    the pieces do not cross each other (surface_apart). Only the run through the middle counts:
    a weld anywhere between the centre and a corner ends the run there, even if the slit opens
    again further out.
    """
    xs = np.asarray(xs, dtype=float)
    cells = np.asarray(cells)
    if len(xs) == 0:  # a mesh smaller than one slice step has nothing to slice
        return Separation(0.0, 0.0, 0.0, 0)
    if cells.shape[1] == 3:
        state = np.array([surface_slice_state(points, cells, x) for x in xs])
    else:
        state = np.array([APART if slice_pieces(points, cells, x) >= 2 else JOINED for x in xs])
    apart = state == APART
    pockets, k = 0, 0
    while k < len(state):
        if state[k] != CROSSING:
            k += 1
            continue
        j = k
        while j < len(state) and state[j] == CROSSING:
            j += 1
        pockets += int(k > 0 and j < len(state) and state[k - 1] == APART and state[j] == APART)
        k = j
    mid = len(xs) // 2
    if not apart[mid]:
        return Separation(float(xs[mid]), float(xs[mid]), 0.0, pockets)
    lo = mid
    while lo > 0 and apart[lo - 1]:
        lo -= 1
    hi = mid
    while hi < len(xs) - 1 and apart[hi + 1]:
        hi += 1
    return Separation(float(xs[lo]), float(xs[hi]), float(xs[hi] - xs[lo]), pockets)


def slice_positions(points, step_mm: float = 0.25) -> np.ndarray:
    """Slice planes across the x range, symmetric about x = 0, offset so they miss mesh vertices."""
    reach = float(np.abs(np.asarray(points)[:, 0]).max())
    half = np.arange(step_mm * 0.5 + 1.234e-4, reach, step_mm)
    return np.concatenate([-half[::-1], half])


# --- how well the display mesh can be embedded -------------------------------------------------


def inside_any_tet(nodes, tets, points, tol=1e-9) -> np.ndarray:
    """Whether each point lies in some tet (barycentric coordinates all >= 0)."""
    return containing_tets(nodes, tets, points, tol) >= 0


def containing_tets(nodes, tets, points, tol=1e-9) -> np.ndarray:
    """For each point, the index of a tet that contains it (barycentric coordinates all >= -tol),
    or -1. A point on a face shared by several tets gets the one it is deepest in (the largest
    smallest barycentric coordinate; the lowest index on a tie), so the answer does not depend on
    the order the tets are tested in."""
    corners = nodes[tets]  # (t, 4, 3)
    a = corners[:, 0]
    inv = np.linalg.inv(np.stack([corners[:, k] - a for k in (1, 2, 3)], axis=2))
    lo, hi = corners.min(axis=1) - tol, corners.max(axis=1) + tol
    # A uniform grid of cells about twice the median tet size: each point only tests the tets
    # whose bounding box touches its cell.
    size = 2 * float(np.median((hi - lo).max(axis=1)))
    origin = lo.min(axis=0)
    first, last = np.floor((lo - origin) / size).astype(int), np.floor((hi - origin) / size).astype(int)
    grid: dict[tuple, list[int]] = {}
    for t, (f, g) in enumerate(zip(first.tolist(), last.tolist())):
        for i in range(f[0], g[0] + 1):
            for j in range(f[1], g[1] + 1):
                for k in range(f[2], g[2] + 1):
                    grid.setdefault((i, j, k), []).append(t)
    cells = np.floor((np.asarray(points) - origin) / size).astype(int)
    found = np.full(len(points), -1, dtype=np.int64)
    for n, (p, cell) in enumerate(zip(points, cells.tolist())):
        near = np.array(grid.get(tuple(cell), []), dtype=int)
        if len(near) == 0:
            continue
        near = near[((lo[near] <= p) & (p <= hi[near])).all(axis=1)]
        local = np.einsum("tij,tj->ti", inv[near], p - a[near])
        bary = np.concatenate([1 - local.sum(axis=1, keepdims=True), local], axis=1)
        depth = bary.min(axis=1)
        if len(depth) and depth.max() >= -tol:
            found[n] = near[int(np.argmax(depth))]  # argmax takes the first of equal values
    return found


def _distance_exact(points, tri) -> np.ndarray:
    """Shortest distance from each point to a set of triangles (n, 3, 3), all pairs."""
    return _distances_exact(points, tri).min(axis=1)


def _distances_exact(points, tri) -> np.ndarray:
    """Distance from each point to each of a set of triangles (n, 3, 3): (points, triangles)."""
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    n = np.cross(b - a, c - a)
    n /= np.linalg.norm(n, axis=1, keepdims=True)
    p = points[:, None, :]
    # Foot of the perpendicular, counted only when it lands inside the triangle.
    h = np.einsum("ptj,tj->pt", p - a, n)
    foot = p - h[..., None] * n
    inside = np.ones(h.shape, dtype=bool)
    for u, v in ((a, b), (b, c), (c, a)):
        inside &= np.einsum("ptj,tj->pt", np.cross(v - u, foot - u), n) >= 0
    d = np.where(inside, np.abs(h), np.inf)
    for u, v in ((a, b), (b, c), (c, a)):
        s = np.clip(np.einsum("ptj,tj->pt", p - u, v - u) / np.einsum("tj,tj->t", v - u, v - u), 0, 1)
        d = np.minimum(d, np.linalg.norm(p - (u + s[..., None] * (v - u)), axis=2))
    return d


def distance_to_triangles(points, tri) -> np.ndarray:
    """Shortest distance from each point to a set of triangles (n, 3, 3)."""
    return nearest_triangles(points, tri)[0]


def nearest_triangles(points, tri) -> tuple[np.ndarray, np.ndarray]:
    """For each point, the shortest distance to a set of triangles (n, 3, 3) and the index of the
    nearest triangle (the lowest index on a tie).

    Triangles are filed in a grid of cells by their bounding boxes. A point first tests the
    triangles filed in its own cell and the 26 around it; if the nearest of those is no farther than
    one cell, no other triangle can be nearer (its bounding box would reach into those cells), so
    the answer is exact. Otherwise the point tests every triangle.
    """
    points = np.asarray(points, dtype=float)
    tri = np.asarray(tri, dtype=float)
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    size = max(float(np.median((hi - lo).max(axis=1))), 1e-9)
    origin = lo.min(axis=0)
    first, last = np.floor((lo - origin) / size).astype(int), np.floor((hi - origin) / size).astype(int)
    grid: dict[tuple, list[int]] = {}
    for t, (f, g) in enumerate(zip(first.tolist(), last.tolist())):
        for i in range(f[0], g[0] + 1):
            for j in range(f[1], g[1] + 1):
                for k in range(f[2], g[2] + 1):
                    grid.setdefault((i, j, k), []).append(t)
    cells = np.floor((points - origin) / size).astype(int)
    around = [(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)]
    best = np.empty(len(points))
    which = np.empty(len(points), dtype=np.int64)
    for n, (p, (ci, cj, ck)) in enumerate(zip(points, cells.tolist())):
        near = sorted({t for di, dj, dk in around for t in grid.get((ci + di, cj + dj, ck + dk), ())})
        d = _distances_exact(p[None], tri[near])[0] if near else np.zeros(0)
        if not near or d.min() > size:
            near = list(range(len(tri)))
            d = _distances_exact(p[None], tri)[0]
        i = int(np.argmin(d))
        best[n], which[n] = d[i], near[i]
    return best, which


# Far below the smallest tet a mesh may have (MIN_TET_VOLUME_MM3); only tells flat from solid.
FLAT_TET_VOLUME_MM3 = 1e-12


def outside_distances(mesh: TetMesh, points) -> np.ndarray:
    """How far each point is outside the tet mesh: 0 inside, else distance to its boundary."""
    points = np.asarray(points, dtype=float)
    # A flat tet encloses nothing, and its edge matrix cannot be inverted: leave it out, so a bad
    # mesh still gets measured and check() can report it instead of stopping on LinAlgError.
    solid = mesh.tets[np.abs(signed_volumes(mesh.nodes, mesh.tets)) > FLAT_TET_VOLUME_MM3]
    inside = inside_any_tet(mesh.nodes, solid, points) if len(solid) else np.zeros(len(points), dtype=bool)
    out = np.zeros(len(points))
    if (~inside).any():
        out[~inside] = distance_to_triangles(points[~inside], mesh.nodes[boundary_faces(mesh.tets)])
    return out


# --- the checks a mesh must pass before it is saved -------------------------------------------


@dataclass
class Report:
    quality: Quality
    topology: Topology
    surface_genus: int
    expected_genus: int  # surface genus plus pockets: what the solid the surface encloses has
    surface_separation: Separation
    separation: Separation
    separation_applicable: bool  # False when the surface has no slice with the lips apart
    separation_ratio: float | None  # tet width / surface width; None when not applicable
    asymmetry_mm: float  # |left loss - right loss| against the surface's own separated run
    outside_fraction: float  # display vertices outside every tet
    outside_p95_mm: float  # 95th percentile of how far outside, over all display vertices
    outside_max_mm: float
    failures: list[str]
    notes: list[str]  # checks that could not be made; they do not fail the mesh but must be read


# Upper and lower lip must stay apart over at least this share of the width where the surface
# itself has them apart (T-04).
MIN_SEPARATION_RATIO = 0.95
# Hard floors on tet quality (the committed lip mesh has 10.4 degrees and 0.0043 mm3). Below them
# FEBio's element Jacobians get so small that a few mm of motion turns a tet inside out.
MIN_DIHEDRAL_DEG = 5.0
MIN_TET_VOLUME_MM3 = 0.001


def check(mesh: TetMesh, vertices_mm, triangles, step_mm: float = 0.25, *, lip_seam: bool = True) -> Report:
    """Measure a tet mesh against the surface it came from; failures lists what is wrong."""
    vertices = np.asarray(vertices_mm, dtype=float)
    triangles = np.asarray(triangles)
    q = quality(mesh)
    topo = topology(mesh)
    _, _, _, surface_genus = surface_topology(triangles)
    xs = slice_positions(vertices, step_mm) if lip_seam else ()
    want = separation(vertices, triangles, xs)
    got = separation(mesh.nodes, mesh.tets, xs)
    # Where a self-intersecting surface crosses the slit shut and it opens again further out, the
    # opening is a pocket through the lip, front to back: a handle the solid has although the
    # surface, counted as a surface, does not. The lips have one past each mouth corner's
    # crossing (docs/05 pit 9, docs/13 E-03). A faithful tet mesh keeps them.
    expected_genus = surface_genus + want.pockets
    # A surface with no slice that has the lips apart (e.g. a mouth closed all along) gives
    # nothing to compare the tets with. Say so; do not let it pass as a perfect match.
    applicable = want.width_mm > 0
    ratio = got.width_mm / want.width_mm if applicable else None
    asymmetry = abs((got.start_mm - want.start_mm) - (want.end_mm - got.end_mm)) if applicable else 0.0
    out = outside_distances(mesh, vertices)

    failures = []
    notes = []
    if (signed_volumes(mesh.nodes, mesh.tets) <= 0).any():
        failures.append("some tets are inverted or flat")
    if q.min_dihedral_deg <= MIN_DIHEDRAL_DEG:
        failures.append(f"a tet has a dihedral angle of {q.min_dihedral_deg:.2f} degrees (need more than {MIN_DIHEDRAL_DEG:g})")
    if q.min_tet_volume_mm3 <= MIN_TET_VOLUME_MM3:
        failures.append(f"a tet has a volume of {q.min_tet_volume_mm3:.5f} mm3 (need more than {MIN_TET_VOLUME_MM3:g})")
    if topo.components != 1:
        failures.append(f"the solid is in {topo.components} pieces, expected 1")
    if topo.nonmanifold_edges or topo.nonmanifold_vertices:
        failures.append(
            f"boundary is not a manifold: {topo.nonmanifold_edges} edges, {topo.nonmanifold_vertices} vertices"
        )
    if lip_seam and topo.boundary_genus != expected_genus:
        failures.append(
            f"boundary genus {topo.boundary_genus}, expected {expected_genus} (the surface's {surface_genus} "
            f"plus {expected_genus - surface_genus} pockets where the slit opens again)"
        )
    if not applicable:
        notes.append(
            "separation check not applicable: the surface has no slice where upper and lower lip "
            "are apart, so the mesh could not be compared with it"
        )
    elif ratio < MIN_SEPARATION_RATIO:
        failures.append(
            f"upper and lower lip apart over {got.width_mm:.2f} mm, {ratio:.0%} of the surface's "
            f"{want.width_mm:.2f} mm (need {MIN_SEPARATION_RATIO:.0%})"
        )
    if applicable and asymmetry > q.median_edge_mm:
        failures.append(f"separation lost {asymmetry:.2f} mm more on one side than the other")
    return Report(
        q, topo, surface_genus, expected_genus, want, got, applicable, ratio, asymmetry,
        float((out > 0).mean()), float(np.percentile(out, 95)), float(out.max()), failures, notes,
    )  # fmt: skip


# --- the regular lattice (ADR-44) ---------------------------------------------------------------

KIND_FINE = "fine"  # a file without a `kind` field: fTetWild, upper and lower lip kept apart
KIND_LATTICE = "lattice"
KINDS = (KIND_FINE, KIND_LATTICE)

# 6 tets per cube, all along the diagonal (0,0,0) -> (1,1,1): one per order of the three axes.
# Every cube is cut the same way, so the triangles on a shared face are the same on both sides and
# neighbouring cubes conform without any extra node.
_KUHN = np.array(
    [
        [np.zeros(3, int), np.eye(3, dtype=int)[a], np.eye(3, dtype=int)[a] + np.eye(3, dtype=int)[b], np.ones(3, int)]
        for a, b, _ in itertools.permutations(range(3))
    ]
)  # (6, 4, 3) corner offsets


def surface_samples(vertices, triangles, step_mm: float) -> np.ndarray:
    """Every vertex, plus on each triangle the points of a barycentric grid whose spacing is at most
    step_mm along the triangle's longest edge. Deterministic: no random numbers."""
    vertices = np.asarray(vertices, dtype=np.float64)
    triangles = np.asarray(triangles)
    out = [vertices]
    for a, b, c in vertices[triangles]:
        longest = max(np.linalg.norm(b - a), np.linalg.norm(c - a), np.linalg.norm(c - b))
        n = int(np.ceil(longest / step_mm))
        if n < 2:
            continue
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        i, j = i[keep][:, None], j[keep][:, None]
        out.append((i * b + j * c + (n - i - j) * a) / n)
    return np.concatenate(out)


def lattice_origin(vertices, shift_mm=(0.0, 0.0, 0.0)) -> np.ndarray:
    """The lattice's origin: the minimum corner of the surface's bounding box, moved back by
    shift_mm (0 for the product; the sensitivity runs of ADR-44 use half a cell)."""
    return np.asarray(vertices, dtype=np.float64).min(axis=0) - np.asarray(shift_mm, dtype=np.float64)


def lattice_cubes(vertices, triangles, cell_mm: float, shift_mm=(0.0, 0.0, 0.0)) -> tuple[np.ndarray, int]:
    """The cubes (integer indices, lexicographic order) that hold lip material, and how many of
    them a surface sample touches.

    A cube is kept when (a) a surface sample falls in it (a cube is [i, i+1) cells, so a sample on
    a shared face goes to the higher cube), or (b) it cannot be reached from outside through empty
    cubes (6-neighbours): the lips are a closed shell, so what it encloses is filled.
    """
    origin = lattice_origin(vertices, shift_mm)
    # A sample made as a weighted sum of corners can land one rounding step outside the bounding box
    # the lattice starts at (and so in a cube of index -1); it cannot really be there.
    vertices = np.asarray(vertices, dtype=np.float64)
    samples = np.clip(surface_samples(vertices, triangles, cell_mm / 4.0), vertices.min(axis=0), vertices.max(axis=0))
    index = np.floor((samples - origin) / cell_mm).astype(np.int64)
    # Pad by one empty cube all round so the outside is one connected region.
    occupied = np.zeros(index.max(axis=0) + 3, dtype=bool)
    occupied[tuple((index + 1).T)] = True
    outside = np.zeros_like(occupied)
    outside[0, 0, 0] = True
    while True:
        grown = outside.copy()
        for axis in range(3):
            grown |= np.roll(outside, 1, axis) | np.roll(outside, -1, axis)
        grown &= ~occupied
        if (grown == outside).all():
            break
        outside = grown
    return np.argwhere(~outside) - 1, int(occupied.sum())


def lattice_tetrahedralize(vertices_mm, triangles, cell_mm: float, shift_mm=(0.0, 0.0, 0.0)) -> TetMesh:
    """Fill the solid a closed surface encloses with cubes of edge cell_mm, 6 positive tets each,
    nodes welded where cubes meet. The same input always gives the same bytes (ADR-44).

    The upper and lower lip are NOT kept apart: a cube that holds both is one cube. That is the
    point: Ziva's own mesh is this coarse, and the lips move as one body there.
    """
    vertices = np.asarray(vertices_mm, dtype=np.float64)
    faces = np.asarray(triangles)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or faces.ndim != 2 or faces.shape[1] != 3:
        raise ValueError("expected vertices as (n, 3) and triangles as (m, 3); split quads first")
    if not cell_mm > 0:
        raise ValueError(f"the cell size must be positive, got {cell_mm} mm")
    cubes, _ = lattice_cubes(vertices, faces, cell_mm, shift_mm)
    corners = (cubes[:, None, None, :] + _KUHN[None]).reshape(-1, 4, 3)
    lattice_nodes, inverse = np.unique(corners.reshape(-1, 3), axis=0, return_inverse=True)
    tets = inverse.reshape(-1, 4).astype(np.int64)
    nodes = lattice_origin(vertices, shift_mm) + lattice_nodes * cell_mm
    flip = signed_volumes(nodes, tets) < 0
    tets[flip] = tets[flip][:, [0, 2, 1, 3]]
    return TetMesh(nodes, tets)


# A display vertex must lie in a tet; this much slack is only for rounding on a shared face.
LATTICE_OUTSIDE_TOL_MM = 1e-6
# The embedded display mesh at rest must come back to the surface to rounding.
LATTICE_REST_TOL_MM = 1e-6


@dataclass
class LatticeReport:
    quality: Quality
    components: int  # pieces of the solid (face-connected tets); must be 1
    overused_faces: int  # faces shared by more than two tets; must be 0 (the cubes conform)
    outside_count: int  # display vertices outside every tet, beyond LATTICE_OUTSIDE_TOL_MM
    outside_max_mm: float
    embedded_rest_max_mm: float  # largest difference between the embedded display mesh at rest and the surface
    rebuild_identical: bool | None  # building again from the same input gives the same content hash
    cubes_touched: int | None  # cubes a surface sample falls in
    cubes_kept: int | None  # touched cubes plus the ones they enclose
    boundary_genus: int  # informational: a welded lattice need not have a manifold boundary
    nonmanifold_edges: int  # informational
    failures: list[str]


def check_lattice(mesh: TetMesh, vertices_mm, triangles, cell_mm: float, shift_mm=(0.0, 0.0, 0.0), *,
                  check_rebuild: bool = True) -> LatticeReport:
    """The checks a lattice mesh must pass before it is saved (ADR-44): its own, not `check`'s.

    `check` asks for what fTetWild is meant to give (lips apart, manifold boundary, the surface's
    genus); a welded lattice has none of that by design, so those are not asked here, and the fine
    mesh keeps being held to them. Asked here: positive, non-degenerate tets (the fine mesh's
    floors), one piece, conforming faces, every display vertex inside a tet, the embedded display
    mesh at rest equal to the surface, and the same bytes when built again.
    """
    from asrp_core import embed  # embed imports this module; imported here to avoid the cycle

    vertices = np.asarray(vertices_mm, dtype=np.float64)
    q = quality(mesh)
    faces = np.concatenate([mesh.tets[:, list(f)] for f in _OPPOSITE_FACES])
    _, counts = np.unique(np.sort(faces, axis=1), axis=0, return_counts=True)
    components = tet_components(mesh.tets)
    out = outside_distances(mesh, vertices)
    # Flat tets cannot be inverted for the embedding; the volume check below reports them, so leave
    # them out here and let a bad mesh be measured instead of stopping on LinAlgError.
    solid = TetMesh(mesh.nodes, mesh.tets[np.abs(signed_volumes(mesh.nodes, mesh.tets)) > FLAT_TET_VOLUME_MM3])
    if len(solid.tets):
        embedding = embed.embed(solid, vertices)
        rest_error = float(np.linalg.norm(embed.apply(embedding, mesh.nodes) - vertices, axis=1).max())
    else:
        rest_error = float("inf")
    identical = None
    kept, touched = None, None
    if check_rebuild:
        again = lattice_tetrahedralize(vertices, triangles, cell_mm, shift_mm)
        identical = content_sha256(again.nodes, again.tets) == content_sha256(mesh.nodes, mesh.tets)
        cubes, touched = lattice_cubes(vertices, triangles, cell_mm, shift_mm)
        kept = len(cubes)
    bad_edges, _, _, genus = surface_topology(boundary_faces(mesh.tets))

    failures = []
    if (signed_volumes(mesh.nodes, mesh.tets) <= 0).any():
        failures.append("some tets are inverted or flat")
    if q.min_dihedral_deg <= MIN_DIHEDRAL_DEG:
        failures.append(f"a tet has a dihedral angle of {q.min_dihedral_deg:.2f} degrees (need more than {MIN_DIHEDRAL_DEG:g})")
    if q.min_tet_volume_mm3 <= MIN_TET_VOLUME_MM3:
        failures.append(f"a tet has a volume of {q.min_tet_volume_mm3:.5f} mm3 (need more than {MIN_TET_VOLUME_MM3:g})")
    if components != 1:
        failures.append(f"the solid is in {components} pieces, expected 1")
    if (counts > 2).any():
        failures.append(f"{int((counts > 2).sum())} faces are shared by more than two tets: the cubes do not conform")
    if (out > LATTICE_OUTSIDE_TOL_MM).any():
        failures.append(
            f"{int((out > LATTICE_OUTSIDE_TOL_MM).sum())} display vertices lie outside every tet "
            f"(farthest {out.max():.4f} mm; allowed {LATTICE_OUTSIDE_TOL_MM:g} mm)"
        )
    if rest_error > LATTICE_REST_TOL_MM:
        failures.append(f"the embedded display mesh at rest differs from the surface by {rest_error:.3g} mm")
    if identical is False:
        failures.append("building again from the same input gave different bytes")
    return LatticeReport(
        q, components, int((counts > 2).sum()), int((out > LATTICE_OUTSIDE_TOL_MM).sum()), float(out.max()),
        rest_error, identical, touched, kept, genus, bad_edges, failures,
    )  # fmt: skip


def mesh_kind(meta: dict) -> str:
    """Which kind of mesh a loaded file is, by its `kind` field. A file without the field is the
    fine mesh: data/tetmesh/lips.json was written before the field existed and stays as it is."""
    return meta.get("kind", KIND_FINE)


# --- on disk ----------------------------------------------------------------------------------


def content_sha256(nodes, tets) -> str:
    """Hash of the mesh itself: nodes as little-endian float64, then tets as little-endian int64."""
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(nodes, dtype="<f8").tobytes())
    h.update(np.ascontiguousarray(tets, dtype="<i8").tobytes())
    return h.hexdigest()


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path: Path, mesh: TetMesh, meta: dict) -> str:
    """Write the mesh as JSON, one node or tet per line, with meta and the content hash.

    meta carries what the reader needs to trust and reproduce it: units, axes, the source
    surface's hash, parameters, tool versions, quality. Returns the content hash.
    """
    digest = content_sha256(mesh.nodes, mesh.tets)
    header = {"format": FORMAT, "format_version": FORMAT_VERSION, **meta, "content_sha256": digest}
    # Python's float repr round-trips exactly, so the hash survives the trip through text.
    lines = ["{"] + [f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}," for k, v in header.items()]
    lines.append('  "nodes": [')
    lines += [f"    [{x!r}, {y!r}, {z!r}]," for x, y, z in mesh.nodes.tolist()]
    lines[-1] = lines[-1].rstrip(",")
    lines.append("  ],")
    lines.append('  "tets": [')
    lines += [f"    [{a}, {b}, {c}, {d}]," for a, b, c, d in mesh.tets.tolist()]
    lines[-1] = lines[-1].rstrip(",")
    lines.append("  ]")
    lines.append("}")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return digest


# What the readers of a saved mesh rely on; `load` insists on it so a hand-made or truncated file
# fails with a sentence instead of a KeyError later.
REQUIRED_FIELDS = ("units", "up_axis", "mm_per_scene_unit", "source", "content_sha256", "nodes", "tets")


class ContentMismatch(ValueError):
    def __init__(self, path, expected, actual: str):
        self.expected, self.actual = expected, actual
        recorded = expected[:12] if isinstance(expected, str) else repr(expected)
        super().__init__(
            f"{path} has been changed since it was written (content hash {actual[:12]}, recorded "
            f"{recorded}). Restore it from git or regenerate it with tools/build_tetmesh.py"
        )


@dataclass(frozen=True)
class TetMeshDocument:
    """A tet member already read from an archive, for use with the scene check's reference resolver."""

    name: str
    data: dict

    def is_file(self) -> bool:
        return True

    def __str__(self) -> str:
        return self.name


def load(path: Path | TetMeshDocument, surface: Path | None = None) -> tuple[TetMesh, dict]:
    """Read a saved mesh and check it is the one that was written. Returns (mesh, meta).

    With `surface` (the OBJ the mesh was made from) it also runs `check_source`, so one call tells
    the caller that both the mesh and its source are as they were.
    """
    data = path.data.copy() if isinstance(path, TetMeshDocument) else json.loads(Path(path).read_text(encoding="utf-8"))
    # A list or null is valid JSON too; without this, .get() below raises AttributeError and
    # `asrp check` dies with a traceback instead of reporting the file.
    if not isinstance(data, dict):
        raise ValueError(
            f"{path} is not an {FORMAT} v{FORMAT_VERSION} file (its top level is a "
            f"{type(data).__name__}, not an object); restore it from git or regenerate it with "
            "tools/build_tetmesh.py"
        )
    if data.get("format") != FORMAT or data.get("format_version") != FORMAT_VERSION:
        raise ValueError(
            f"{path} is not an {FORMAT} v{FORMAT_VERSION} file (format {data.get('format')!r}, "
            f"version {data.get('format_version')!r}); regenerate it with tools/build_tetmesh.py"
        )
    missing = [k for k in REQUIRED_FIELDS if k not in data]
    if "source" in data and not (isinstance(data["source"], dict) and "sha256" in data["source"]):
        missing.append("source.sha256")
    if missing:
        raise ValueError(
            f"{path} is missing {', '.join(missing)}, so it cannot be trusted; regenerate it with "
            "tools/build_tetmesh.py"
        )
    if mesh_kind(data) not in KINDS:
        raise ValueError(f"{path} has kind {data['kind']!r}; this reader knows {', '.join(KINDS)}")
    nodes = np.array(data.pop("nodes"), dtype=np.float64).reshape(-1, 3)
    tets = np.array(data.pop("tets"), dtype=np.int64).reshape(-1, 4)
    digest = content_sha256(nodes, tets)
    if digest != data["content_sha256"]:
        raise ContentMismatch(path, data["content_sha256"], digest)
    if surface is not None:
        check_source(data, surface)
    return TetMesh(nodes, tets), data


def check_source(meta: dict, surface: Path) -> None:
    """Fail if the surface the mesh was made from has changed since."""
    digest = file_sha256(surface)
    if digest != meta["source"]["sha256"]:
        raise ValueError(
            f"{surface} is not the surface this tet mesh was made from (sha256 {digest[:12]}, "
            f"recorded {meta['source']['sha256'][:12]}); regenerate it with tools/build_tetmesh.py"
        )


# --- generated meshes: asrp-tetmesh/2 (ADR-64, T-57) ------------------------------------------------------------
#
# Written by asrp_core.tetgen when a scene revision is published. A separate version, not a v1 kind: a v1 reader that
# ignored the ownership would embed by coordinates and could pick the wrong side of two coincident rows, so `load`
# refuses these documents. Field reference: docs/architecture/scene-and-data.md section 1.

KIND_GENERATED = "generated"  # not in KINDS
FORMAT_VERSION_GENERATED = 2
GENERATORS = ("asrp-tetgen/1",)
GENERATED_KEYS = ("format", "format_version", "kind", "units", "up_axis", "mm_per_scene_unit", "generator", "params",
                  "source", "key_sha256", "content_sha256", "ownership_sha256", "openings", "checks", "nodes", "tets",
                  "ownership", "tip_tets")
_ARRAY_KEYS = ("nodes", "tets", "ownership", "tip_tets")
_PARAM_KEYS = ("cell_mm", "split_openings", "midline_x_mm", "origin_mm", "fine_dx_mm", "fine_halvings", "tip_mm",
               "tip_divisor")
_SOURCE_KEYS = ("surface_reference_sha256", "vertex_count", "face_count")
_OPENING_INTS = ("pairs", "welded_pairs", "welded_tets")
_OPENING_KEYS = ("pairs", "welded_pairs", "split_length_mm", "welded_tets")
_CHECK_INTS = ("pieces", "surface_pieces", "split_neighbours", "extrapolated_rows", "fallback_rows")
_CHECK_KEYS = ("pieces", "surface_pieces", "material_mm3", "surface_mm3", "split_neighbours", "extrapolated_rows",
               "min_bary", "min_volume_mm3", "min_dihedral_deg", "fallback_rows")
_WEIGHT_SUM_TOL = 1e-9
_MAX_FINE_HALVINGS = 2


@dataclass(frozen=True, eq=False)
class GeneratedMesh:
    """An `asrp-tetmesh/2` document as arrays. `own_tet[i]`, `own_bary[i]`: the owner tet of surface row i (original
    row order) and the weights for that tet's stored node order (sum 1, may be negative). `meta`: every other field."""

    nodes: np.ndarray  # (n, 3) float64, mm
    tets: np.ndarray  # (m, 4) int64, positively oriented
    own_tet: np.ndarray  # (N,) int64
    own_bary: np.ndarray  # (N, 4) float64
    tip_tets: np.ndarray  # (k,) int64, strictly increasing; empty when welded
    meta: dict


class GeneratedMeshError(ValueError):
    """A refused `asrp-tetmesh/2` document: `code` (invalid, digest_mismatch, unsupported_format), `check` (the broken
    invariant) and `at` (a JSON pointer, "#/params/cell_mm" style)."""

    def __init__(self, code: str, check: str, at: str, message: str):
        super().__init__(message)
        self.code, self.check, self.at = code, check, at


def ownership_sha256(own_tet, own_bary) -> str:
    """Hash of the row ownership: tets as little-endian int64, then weights as little-endian float64."""
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(own_tet, dtype="<i8").tobytes())
    h.update(np.ascontiguousarray(own_bary, dtype="<f8").tobytes())
    return h.hexdigest()


def generated_key_sha256(cell_mm, generator, split_openings, surface_reference_sha256) -> str:
    """The cache key of a generated mesh: sha256 of the canonical JSON of its inputs (as revision_store.canonical)."""
    value = {"cell_mm": cell_mm, "generator": generator, "split_openings": split_openings,
             "surface_reference_sha256": surface_reference_sha256}
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dumps_generated(mesh: GeneratedMesh) -> bytes:
    """The document's bytes: UTF-8 JSON, one node, tet or weight row per line, LF, final newline, floats by repr.
    The bytes are read back before they are returned, so the writer never hands out a document the reader refuses."""
    meta = mesh.meta
    if set(meta) != set(GENERATED_KEYS) - set(_ARRAY_KEYS):
        raise GeneratedMeshError("invalid", "fields", "#", f"meta must hold exactly the non-array fields, not {sorted(meta)}")
    lines = ["{"] + [f"  {json.dumps(k)}: {json.dumps(meta[k], ensure_ascii=False, allow_nan=False)},"
                     for k in GENERATED_KEYS if k not in _ARRAY_KEYS]

    def rows(name, values, indent, last):
        out = [f"{indent}{json.dumps(name)}: ["] + [f"{indent}  [{', '.join(map(repr, r))}]," for r in values]
        if values:
            out[-1] = out[-1].rstrip(",")
        out.append(f"{indent}]" + ("" if last else ","))
        return out

    lines += rows("nodes", [[float(x) for x in r] for r in np.asarray(mesh.nodes, np.float64).tolist()], "  ", False)
    lines += rows("tets", np.asarray(mesh.tets, np.int64).tolist(), "  ", False)
    lines.append('  "ownership": {')
    lines.append(f'    "tet": {json.dumps(np.asarray(mesh.own_tet, np.int64).tolist())},')
    lines += rows("bary", [[float(x) for x in r] for r in np.asarray(mesh.own_bary, np.float64).tolist()], "    ", True)
    lines.append("  },")
    lines.append(f'  "tip_tets": {json.dumps(np.asarray(mesh.tip_tets, np.int64).tolist())}')
    lines.append("}")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    loads_generated(data)
    return data


def _refuse(code: str, check: str, at: str, message: str):
    raise GeneratedMeshError(code, check, at, message)


def _no_constant(token):
    raise ValueError(f"{token} is not a number JSON allows")


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _is_int(x) -> bool:
    return type(x) is int


def _is_float(x) -> bool:
    return type(x) is float and math.isfinite(x)


def _float_rows(value, width) -> bool:
    return isinstance(value, list) and all(isinstance(r, list) and len(r) == width and all(map(_is_float, r)) for r in value)


def _int_list(value) -> bool:
    return isinstance(value, list) and all(map(_is_int, value))


def loads_generated(data: bytes) -> GeneratedMesh:
    """Read an `asrp-tetmesh/2` document strictly: JSON, format, fields, then the structure (shapes and element types),
    then the three stored digests (recomputed), then the value rules. Raises GeneratedMeshError."""
    try:
        doc = json.loads(bytes(data).decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        _refuse("invalid", "json", "#", f"not a JSON document: {exc}")
    if not isinstance(doc, dict):
        _refuse("invalid", "json", "#", f"the top level is a {type(doc).__name__}, not an object")
    if doc.get("format") != FORMAT or doc.get("format_version") != FORMAT_VERSION_GENERATED:
        _refuse("unsupported_format", "format_version", "#/format_version",
                f"not an {FORMAT} v{FORMAT_VERSION_GENERATED} document (format {doc.get('format')!r}, version "
                f"{doc.get('format_version')!r})")
    missing = [k for k in GENERATED_KEYS if k not in doc]
    unknown = [k for k in doc if k not in GENERATED_KEYS]
    if missing or unknown:
        _refuse("invalid", "fields", "#", f"missing fields {missing}, unknown fields {unknown}")
    if doc["kind"] != KIND_GENERATED:
        _refuse("invalid", "kind", "#/kind", f"kind {doc['kind']!r}, expected {KIND_GENERATED!r}")
    scale = doc["mm_per_scene_unit"]
    if doc["units"] != "mm" or doc["up_axis"] != "z" or not (_is_float(scale) and scale > 0):
        _refuse("invalid", "units", "#/units", "units must be mm, up axis z, mm_per_scene_unit a finite number > 0")
    if doc["generator"] not in GENERATORS:
        _refuse("invalid", "generator", "#/generator", f"generator {doc['generator']!r} is not one of {GENERATORS}")

    # structure: container shapes and element types
    params = doc["params"]
    if not isinstance(params, dict) or list(sorted(params)) != sorted(_PARAM_KEYS):
        _refuse("invalid", "params", "#/params", f"params must hold exactly {list(_PARAM_KEYS)}")
    for name in ("cell_mm", "midline_x_mm", "fine_dx_mm"):
        if not _is_float(params[name]):
            _refuse("invalid", "params", f"#/params/{name}", f"{name} must be a finite number")
    if not isinstance(params["split_openings"], bool):
        _refuse("invalid", "params", "#/params/split_openings", "split_openings must be true or false")
    origin = params["origin_mm"]
    if not (isinstance(origin, list) and len(origin) == 3 and all(map(_is_float, origin))):
        _refuse("invalid", "params", "#/params/origin_mm", "origin_mm must be three finite numbers")
    if not _is_int(params["fine_halvings"]):
        _refuse("invalid", "params", "#/params/fine_halvings", "fine_halvings must be an integer")
    if not (params["tip_mm"] is None or _is_float(params["tip_mm"])):
        _refuse("invalid", "params", "#/params/tip_mm", "tip_mm must be null or a finite number")
    if not (params["tip_divisor"] is None or _is_int(params["tip_divisor"])):
        _refuse("invalid", "params", "#/params/tip_divisor", "tip_divisor must be null or an integer")
    source = doc["source"]
    if not isinstance(source, dict) or sorted(source) != sorted(_SOURCE_KEYS):
        _refuse("invalid", "source", "#/source", f"source must hold exactly {list(_SOURCE_KEYS)}")
    sha = source["surface_reference_sha256"]
    if not (isinstance(sha, str) and len(sha) == 64 and all(ch in "0123456789abcdef" for ch in sha)):
        _refuse("invalid", "source", "#/source/surface_reference_sha256", "the surface digest must be 64 lower-case hex digits")
    for name in ("vertex_count", "face_count"):
        if not (_is_int(source[name]) and source[name] >= 0):
            _refuse("invalid", "source", f"#/source/{name}", f"{name} must be an integer >= 0")
    for name in ("key_sha256", "content_sha256", "ownership_sha256"):
        value = doc[name]
        if not (isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)):
            _refuse("invalid", name, f"#/{name}", f"{name} must be 64 lower-case hex digits")
    if not _float_rows(doc["nodes"], 3):
        _refuse("invalid", "nodes", "#/nodes", "nodes must be a list of [x, y, z] finite numbers")
    tets_list = doc["tets"]
    if not (isinstance(tets_list, list) and tets_list
            and all(isinstance(r, list) and len(r) == 4 and all(map(_is_int, r)) for r in tets_list)):
        _refuse("invalid", "tets", "#/tets", "tets must be a non-empty list of four integer node indices")
    ownership = doc["ownership"]
    if not isinstance(ownership, dict) or sorted(ownership) != ["bary", "tet"]:
        _refuse("invalid", "ownership_shape", "#/ownership", "ownership must hold exactly tet and bary")
    if not _int_list(ownership["tet"]):
        _refuse("invalid", "ownership_tet", "#/ownership/tet", "ownership.tet must be a list of integer tet indices")
    if not _float_rows(ownership["bary"], 4):
        _refuse("invalid", "ownership_bary", "#/ownership/bary", "ownership.bary must be a list of four finite weights")
    if len(ownership["tet"]) != len(ownership["bary"]):
        _refuse("invalid", "ownership_shape", "#/ownership", f"{len(ownership['tet'])} owner tets for "
                f"{len(ownership['bary'])} weight rows")
    if source["vertex_count"] != len(ownership["tet"]):
        _refuse("invalid", "source", "#/source/vertex_count", f"vertex_count {source['vertex_count']} for "
                f"{len(ownership['tet'])} owned rows")
    if not _int_list(doc["tip_tets"]):
        _refuse("invalid", "tip_tets", "#/tip_tets", "tip_tets must be a list of integer tet indices")
    openings = doc["openings"]
    if not (isinstance(openings, list) and all(
            isinstance(o, dict) and sorted(o) == sorted(_OPENING_KEYS) and all(_is_int(o[k]) for k in _OPENING_INTS)
            and _is_float(o["split_length_mm"]) for o in openings)):
        _refuse("invalid", "openings", "#/openings", f"openings must be a list of objects with {list(_OPENING_KEYS)}")
    checks = doc["checks"]
    if not (isinstance(checks, dict) and all(k in checks for k in _CHECK_KEYS)
            and all(k in _CHECK_KEYS for k in checks)
            and all(_is_int(v) if k in _CHECK_INTS else _is_float(v) for k, v in checks.items())):
        _refuse("invalid", "checks", "#/checks", f"checks must hold the numbers {list(_CHECK_KEYS)}")

    # the stored digests, recomputed from the fields
    nodes = np.array(doc["nodes"], dtype=np.float64).reshape(-1, 3)
    tets = np.array(tets_list, dtype=np.int64).reshape(-1, 4)
    own_tet = np.array(ownership["tet"], dtype=np.int64)
    own_bary = np.array(ownership["bary"], dtype=np.float64).reshape(-1, 4)
    tips = np.array(doc["tip_tets"], dtype=np.int64)
    for name, actual in (("content_sha256", content_sha256(nodes, tets)),
                         ("ownership_sha256", ownership_sha256(own_tet, own_bary)),
                         ("key_sha256", generated_key_sha256(params["cell_mm"], doc["generator"], params["split_openings"], sha))):
        if actual != doc[name]:
            _refuse("digest_mismatch", name, f"#/{name}", f"{name} is {doc[name][:12]}, the fields give {actual[:12]}")

    # value rules
    split = params["split_openings"]
    tip_div = params["tip_divisor"]
    if (params["cell_mm"] <= 0 or params["midline_x_mm"] != 0.0 or origin[0] != params["midline_x_mm"]
            or params["fine_dx_mm"] <= 0 or not 0 <= params["fine_halvings"] <= _MAX_FINE_HALVINGS
            or (params["tip_mm"] is None) != (tip_div is None) or (not split and tip_div is not None)
            or (tip_div is not None and (tip_div < 2 or params["tip_mm"] != params["cell_mm"] / tip_div))):
        _refuse("invalid", "params", "#/params", "params out of range or inconsistent (cell and spacing > 0, midline "
                "0, halvings 0-2, tip size = cell / tip divisor in split mode only)")
    if len(nodes) == 0 or tets.min() < 0 or tets.max() >= len(nodes):
        _refuse("invalid", "tets", "#/tets", f"a tet refers to a node outside [0, {len(nodes)})")
    if (np.sort(tets, axis=1)[:, 1:] == np.sort(tets, axis=1)[:, :-1]).any():
        _refuse("invalid", "tets", "#/tets", "a tet repeats a node")
    if len(own_tet) and (own_tet.min() < 0 or own_tet.max() >= len(tets)):
        _refuse("invalid", "ownership_tet", "#/ownership/tet", f"an owner tet is outside [0, {len(tets)})")
    if len(own_bary) and np.abs(own_bary.sum(axis=1) - 1).max() > _WEIGHT_SUM_TOL:
        _refuse("invalid", "ownership_bary", "#/ownership/bary", "a row's weights do not sum to 1")
    if len(tips) and (tips.min() < 0 or tips.max() >= len(tets) or (np.diff(tips) <= 0).any()):
        _refuse("invalid", "tip_tets", "#/tip_tets", "tip_tets must be strictly increasing tet indices")
    if (signed_volumes(nodes, tets) <= 0).any():
        _refuse("invalid", "positive_volume", "#/tets", "a tet is inverted or flat")
    if not split and len(tips):
        _refuse("invalid", "tip_tets_welded", "#/tip_tets", "a welded mesh has no tips")
    if (not split and openings) or any(o[k] < 0 for o in openings for k in _OPENING_KEYS) or any(
            o["welded_pairs"] > o["pairs"] for o in openings):
        _refuse("invalid", "openings", "#/openings", "openings must be empty when welded, with counts >= 0 and no more "
                "welded pairs than pairs")
    if any(v < 0 for k, v in checks.items() if k in _CHECK_INTS):
        _refuse("invalid", "checks", "#/checks", "counts in checks must be >= 0")
    meta = {k: doc[k] for k in GENERATED_KEYS if k not in _ARRAY_KEYS}
    return GeneratedMesh(nodes, tets, own_tet, own_bary, tips, meta)

