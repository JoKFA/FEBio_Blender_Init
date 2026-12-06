"""Landmark skinning (T-09; docs/03 section 4): the lab's second layer, applied on top of the physics.

The lab moves 300 landmarks and skins the lip mesh with them. Every landmark only translates and its
rest matrix is a pure translation, so full linear blend skinning reduces exactly to

    v' = v + sum_i w_i t_i          (rows of the weights sum to 1)

for any input vertex v, including the physics result. `deform` is that formula and is the one kernel
the run (and, through T-31, the lab's training code) calls: arrays in, array out, no files, no
globals, no unit conversion. `deform_matrices` is the general matrix form; it is used to prove the
conversion and the reduction in the tests, not by a run.

All matrices are column vectors written as (4, 4) arrays, mm, Z up (see asrp_core.asset.skin).
"""

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

FORMAT = "asrp-skin/1"
SUM_TOLERANCE = 1e-6  # how far a vertex's weights may be from summing to 1


class SkinError(ValueError):
    """The skin file or the arrays cannot be used; the message says what is wrong and what to do."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


@dataclass
class Skin:
    names: list[str]
    rest_world: np.ndarray  # (K, 4, 4)
    bind_pre: np.ndarray  # (K, 4, 4)
    geom: np.ndarray  # (4, 4)
    weights: np.ndarray  # (V, K) float64, dense; row v holds vertex v's weight on each landmark
    mesh: str = ""  # the export's name of the mesh the weights belong to ("" for a file that does not say)


def load(path) -> Skin:
    """Read an `asrp-skin/1` file (written by the importer)."""
    path = Path(path)
    if not path.is_file():
        raise SkinError(f"{path} does not exist; re-run the asset import")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SkinError(f"{path} is not valid JSON (line {e.lineno}: {e.msg}); re-run the asset import") from None
    return from_document(data, path)


def mesh_source_file(mesh):
    return f"mesh_{mesh}.obj"


def from_document(data, path) -> Skin:
    """Read an already decoded skin, identifying the field on a validation failure."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        found = data.get("format") if isinstance(data, dict) else type(data).__name__
        raise SkinError(f"{path} has format {found!r}; this asrp reads {FORMAT!r}. Re-run the asset import", "format")

    def damaged(field, reason):
        return SkinError(f"{path}: {field}: {reason}; re-run the asset import", field)

    def matrix(field, shape):
        try:
            values = np.asarray(data[field], dtype=np.float64)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise damaged(field, str(exc)) from exc
        if values.shape != shape or not np.isfinite(values).all():
            raise damaged(field, f"matrix values do not fit shape {shape} with finite entries")
        return values.reshape(*shape[:-1], 4, 4)

    if not isinstance(data.get("names"), list):
        raise damaged("names", "expected an array of landmarks")
    names = [str(n) for n in data["names"]]
    k = len(names)
    rest_world, bind_pre = (matrix(field, (k, 16)) for field in ("rest_world", "bind_pre"))
    geom = matrix("geom", (16,))
    sparse = data.get("weights")
    if not isinstance(sparse, list):
        raise damaged("weights", "expected an array of weight rows")
    dense = np.zeros((len(sparse), k), dtype=np.float64)
    for v, pairs in enumerate(sparse):
        if not isinstance(pairs, list):
            raise damaged("weights", f"vertex {v} needs an array of weight pairs")
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise damaged("weights", f"vertex {v} needs landmark/weight pairs")
            i, w = pair
            if type(i) is not int or not 0 <= i < k:
                raise damaged("weights", f"vertex {v} names landmark {i}, but there are {k}")
            if type(w) not in (int, float) or not -float("inf") < w < float("inf"):
                raise damaged("weights", "a weight is not a finite number")
            if w < 0:
                raise damaged("weights", "a weight is negative")
            try:
                dense[v, i] += w
            except OverflowError as exc:
                raise damaged("weights", "a weight is out of range") from exc
    bad = np.flatnonzero(np.abs(dense.sum(axis=1) - 1.0) > SUM_TOLERANCE)
    if len(bad):
        raise damaged("weights", f"{len(bad)} vertices have weights that do not sum to 1 (first: vertex {bad[0]})")
    mesh = data.get("mesh")
    return Skin(names, rest_world, bind_pre, geom, dense, mesh if isinstance(mesh, str) else "")


def deform(base, weights, translations) -> np.ndarray:
    """base + weights @ translations.

    base: (V, 3) or (F, V, 3); weights: (V, K); translations: (K, 3) or (F, K, 3), relative to rest.
    Returns float64 with base's shape. With every translation exactly zero the result equals `base`
    bit for bit."""
    base = np.asarray(base, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    t = np.asarray(translations, dtype=np.float64)
    if weights.ndim != 2:
        raise SkinError(f"weights must be (vertices, landmarks), got shape {weights.shape}")
    v, k = weights.shape
    if base.ndim not in (2, 3) or base.shape[-2:] != (v, 3):
        raise SkinError(f"base must be ({v}, 3) or (frames, {v}, 3) for these weights, got shape {base.shape}")
    if t.ndim not in (2, 3) or t.shape[-2:] != (k, 3):
        raise SkinError(
            f"translations must be ({k}, 3) or (frames, {k}, 3) for these weights, got shape {t.shape}"
        )
    if t.ndim == 3 and base.ndim == 3 and t.shape[0] != base.shape[0]:
        raise SkinError(f"base has {base.shape[0]} frames but translations has {t.shape[0]}; they must match")
    if t.ndim == 3 and base.ndim == 2:
        base = np.broadcast_to(base, (t.shape[0], v, 3))
    if not t.any():  # nothing moves: the same bytes back (base + 0.0 would turn a -0.0 into +0.0)
        return base.copy()
    # (V, K) @ (K, 3) and (V, K) @ (F, K, 3) both broadcast to (..., V, 3).
    return base + weights @ t


def deform_matrices(vertices, skin: Skin, world, *, local: bool = False) -> np.ndarray:
    """General linear blend skinning: v' = sum_i w_i (world_i @ bind_pre_i @ [v, 1])[:3].

    vertices: (V, 3) mm; world: (K, 4, 4) landmark world matrices. Returns (V, 3) float64.

    The skin's geometry matrix (`skin.geom`, Maya's geomMatrix: the mesh's own transform when it was bound) takes the
    mesh's local points into the space the landmarks live in. By default (`local=False`) the vertices are already
    in that space, which is how the import writes every mesh (the export applied the mesh's world matrix, ADR-18),
    so the geometry matrix is not applied. With `local=True` the vertices are in the mesh's local space: they go
    through geom first and the result comes back through its inverse, v' = geom^-1 @ (sum_i ... @ geom @ [v, 1])."""
    vertices = np.asarray(vertices, dtype=np.float64)
    world = np.asarray(world, dtype=np.float64)
    k = len(skin.names)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.shape[0] != skin.weights.shape[0]:
        raise SkinError(f"vertices must be ({skin.weights.shape[0]}, 3), got shape {vertices.shape}")
    if world.shape != (k, 4, 4):
        raise SkinError(f"world must be ({k}, 4, 4), got shape {world.shape}")
    homogeneous = np.concatenate([vertices, np.ones((len(vertices), 1))], axis=1)  # (V, 4)
    if local:
        homogeneous = homogeneous @ skin.geom.T
    full = world @ skin.bind_pre  # (K, 4, 4)
    out = np.zeros_like(vertices)
    for i in range(k):
        column = skin.weights[:, i]
        used = np.flatnonzero(column)
        if len(used):
            moved = homogeneous[used] @ full[i].T  # (n, 4)
            out[used] += column[used, None] * moved[:, :3]
    if local:
        out = (np.concatenate([out, np.ones((len(out), 1))], axis=1) @ np.linalg.inv(skin.geom).T)[:, :3]
    return out


def translations_to_world(skin: Skin, translations) -> np.ndarray:
    """(K, 3) translations relative to rest -> (K, 4, 4) world matrices: the rest matrix with the
    translation added to its translation column."""
    t = np.asarray(translations, dtype=np.float64)
    if t.shape != (len(skin.names), 3):
        raise SkinError(f"translations must be ({len(skin.names)}, 3), got shape {t.shape}")
    world = skin.rest_world.copy()
    world[:, :3, 3] += t
    return world
