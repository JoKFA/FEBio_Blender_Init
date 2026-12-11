"""The landmark layer's geometry, without any scene file (T-55; docs/04 section 12.4).

The lab's training step: turn the jaw, move the landmarks to absolute world positions, read the surface's world
vertices, without advancing time. `final_shape` is that as one stateless numpy function over a `LipModel` (the skin
weights, the landmarks' rest positions, the base shape and the scene's scale). Where the model comes from is the
caller's business: `asrp_core.final_shape` builds one from a scene; this module reads no file.
"""

from dataclasses import dataclass

import numpy as np

from asrp_core import skinning
from asrp_core.asset import coords

ROTATION_TOLERANCE = 1e-6
JAW_CHANGES_BASE = ("no", "resolve")


class FinalShapeError(ValueError):
    """The inputs or the run folder cannot be used; the message says what is wrong and what to do."""


@dataclass(frozen=True)
class LipModel:
    """Everything `final_shape` needs, loaded once. The arrays are read-only: a training loop that edits one in
    place gets an error instead of a silently different base on every later step."""

    names: tuple[str, ...]  # landmark names, in the scene's order (oor_01 .. oor_300)
    weights: np.ndarray  # (V, K)
    landmark_rest_scene: np.ndarray  # (K, 3) rest positions, the lab's convention (scene units, Y up)
    base_mm: np.ndarray  # (V, 3) the base shape, mm, Z up
    base: str  # "settled" or "rest": what base_mm is
    mm_per_scene_unit: float


# --- the function ------------------------------------------------------------------------------------


def _check_rotation(jaw_rotation) -> bool:
    """Refuse anything that is not a rotation; True when it is a real turn (not the identity)."""
    if jaw_rotation is None:
        return False
    try:
        r = np.asarray(jaw_rotation, dtype=np.float64)
    except (TypeError, ValueError):
        raise FinalShapeError("jaw_rotation must be a 3x3 rotation matrix of numbers (or None for no rotation)") from None
    if r.shape != (3, 3):
        raise FinalShapeError(f"jaw_rotation must be a 3x3 rotation matrix, got shape {r.shape}")
    if not np.isfinite(r).all():
        raise FinalShapeError("jaw_rotation holds a value that is not a finite number")
    if np.abs(r @ r.T - np.eye(3)).max() > ROTATION_TOLERANCE:
        raise FinalShapeError(
            f"jaw_rotation is not a rotation: its rows are not orthonormal (tolerance {ROTATION_TOLERANCE}); "
            "pass a 3x3 rotation matrix, composed by multiplying the per-step rotations"
        )
    det = float(np.linalg.det(r))
    if abs(det - 1.0) > ROTATION_TOLERANCE:
        raise FinalShapeError(
            f"jaw_rotation is not a rotation: its determinant is {det!r}, not +1 (a mirror is not allowed)"
        )
    return bool(np.abs(r - np.eye(3)).max() > ROTATION_TOLERANCE)


def final_shape(model: LipModel, jaw_rotation, landmark_positions, *, jaw_changes_base: str = "no") -> np.ndarray:
    """The lip vertices for one step. Inputs and output are in the lab's convention.

    model: a LipModel (see final_shape).
    jaw_rotation: 3x3 rotation matrix (world axes), the jaw's rotation relative to rest; None is identity.
        It is validated and does not change the result (see jaw_changes_base).
    landmark_positions: (K, 3) ABSOLUTE world positions, scene units, Y up, in the model's order
        (oor_01 .. oor_300).
    jaw_changes_base: only "no": the base shape does not depend on the jaw rotation. Measured on the
        Ziva machine (Q20, docs/13 E-11): turning the jaw within a frame does not make Ziva re-solve.
        "resolve" raises: there is no such mode.

    Returns (V, 3) float64: the world position (scene units, Y up) of every lip vertex, in the mesh's
    vertex order. Stateless and deterministic; the inputs are not modified and nothing is written."""
    if jaw_changes_base == "resolve":
        raise FinalShapeError(
            "jaw_changes_base='resolve' does not exist: Q20 was measured on the Ziva machine (docs/13 E-11), "
            "Ziva does not re-solve when the jaw turns within a frame, so the base shape does not depend on the "
            "jaw. Use jaw_changes_base='no' (the default)"
        )
    if jaw_changes_base not in JAW_CHANGES_BASE:
        raise FinalShapeError(f"jaw_changes_base must be one of {JAW_CHANGES_BASE}, got {jaw_changes_base!r}")
    _check_rotation(jaw_rotation)  # validated; it does not change the result (Q20, measured)
    k = len(model.names)
    try:
        positions = np.asarray(landmark_positions, dtype=np.float64)
    except (TypeError, ValueError):
        raise FinalShapeError(f"landmark_positions must be a ({k}, 3) array of numbers") from None
    if positions.shape != (k, 3):
        raise FinalShapeError(
            f"landmark_positions must have shape ({k}, 3): one absolute world position per landmark, in the "
            f"order {model.names[0]}..{model.names[-1]}; got {positions.shape}"
        )
    if not np.isfinite(positions).all():
        raise FinalShapeError("landmark_positions holds a value that is not a finite number")
    scale = model.mm_per_scene_unit
    translations_scene = positions - model.landmark_rest_scene
    translations_mm = coords.to_mm_zup(translations_scene, scale)  # linear, so right for differences
    shape_mm = skinning.deform(model.base_mm, model.weights, translations_mm)
    return coords.from_mm_zup(shape_mm, scale)
