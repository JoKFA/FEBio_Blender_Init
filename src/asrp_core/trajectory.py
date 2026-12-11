"""Rigid driver transforms: the hinge motion generator, blends of a parent driver's turn, and the rigid check
(T-05, T-06a; ADR-21). Segment files (asrp-segment/1) carry these transforms per driver.

Each transform is a 4x4 rigid transform in mm, Z up: the world transform of the driver relative
to its rest pose, so a bone that follows it moves its rest-pose points p to T @ p. Column-vector
convention (translation in the last column), written row by row, so the translation is at
indices 3, 7 and 11. Maya stores its matrices the other way (row vectors, translation at 12-14);
convert before writing one here (ADR-21).
"""

import math

import numpy as np

# How far a transform may be from rigid (rotation part orthonormal with determinant 1, last row
# 0 0 0 1). Round-trip through text keeps ~1e-16; this only lets through rounding, not a scale.
RIGID_TOLERANCE = 1e-6
TITLE_MAX = 34  # characters of a segment's optional "title" (store-and-results-interface.md 2.1)


def hinge_transforms(pivot_mm, axis, angles_rad) -> list[list[float]]:
    """One rigid transform per angle: a right-handed turn by that angle about `axis` through
    `pivot_mm` (mm, Z up). Used to make a stand-in motion when there is no lab trajectory (T-06a,
    ADR-21) and to write the S1 example."""
    ax = [float(a) for a in axis]
    norm = math.sqrt(sum(a * a for a in ax))
    if norm == 0:
        raise ValueError("the hinge axis is the zero vector; give it a direction")
    x, y, z = (a / norm for a in ax)
    px, py, pz = (float(p) for p in pivot_mm)
    out = []
    for angle in angles_rad:
        c, s = math.cos(angle), math.sin(angle)
        t = 1 - c
        # Rodrigues' rotation matrix.
        r = [
            [t * x * x + c, t * x * y - s * z, t * x * z + s * y],
            [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
            [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
        ]
        # Turning about the pivot: p' = R (p - pivot) + pivot, so the translation is pivot - R pivot.
        tx = px - (r[0][0] * px + r[0][1] * py + r[0][2] * pz)
        ty = py - (r[1][0] * px + r[1][1] * py + r[1][2] * pz)
        tz = pz - (r[2][0] * px + r[2][1] * py + r[2][2] * pz)
        out.append([*r[0], tx, *r[1], ty, *r[2], tz, 0.0, 0.0, 0.0, 1.0])
    return out


def _skew(w):
    return np.array([[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]])


def _log_rotation(r) -> np.ndarray:
    """The rotation vector w (axis times angle, rad) of a rotation matrix; the angle is in [0, pi)."""
    vee = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]])
    s = float(np.linalg.norm(vee)) / 2
    c = (float(np.trace(r)) - 1) / 2
    theta = math.atan2(s, c)
    if theta > math.pi - 1e-6:
        raise ValueError(
            "a rotation of 180 degrees or more from rest cannot be scaled; split the motion into smaller steps"
        )
    return vee / 2 if theta < 1e-8 else vee * (theta / (2 * s))


def _exp_rotation(w) -> np.ndarray:
    theta = float(np.linalg.norm(w))
    k = _skew(w)
    if theta < 1e-8:
        a, b = 1.0, 0.5
    else:
        a, b = math.sin(theta) / theta, (1 - math.cos(theta)) / theta**2
    return np.eye(3) + a * k + b * (k @ k)


def _left_jacobian(w) -> np.ndarray:
    """V(w) with exp(w, t) = (exp(w), V t): the matrix that turns the screw's translation part into the
    transform's translation."""
    theta = float(np.linalg.norm(w))
    k = _skew(w)
    if theta < 1e-8:
        return np.eye(3)
    return np.eye(3) + (1 - math.cos(theta)) / theta**2 * k + (theta - math.sin(theta)) / theta**3 * (k @ k)


def blend_transforms(parent_transforms, factor) -> list[list[float]]:
    """A derived driver's transforms (docs/04 section 5.1): for each of the parent's frames, a fraction of
    the whole rigid motion, exp(factor * log T) on SE(3). factor 0 is the identity, factor 1 is the parent.
    For a pure turn about a hinge this is the turn by factor times the angle about the same hinge; any
    translation and off-axis turning of the parent is scaled too. Blending twice adds the factors."""
    out = []
    for m in parent_transforms:
        rot = np.array([m[0:3], m[4:7], m[8:11]], dtype=float)
        t = np.array([m[3], m[7], m[11]], dtype=float)
        w = _log_rotation(rot)
        u = np.linalg.solve(_left_jacobian(w), t)
        fw = factor * w
        r2 = _exp_rotation(fw)
        t2 = _left_jacobian(fw) @ (factor * u)
        rows = [[*r2[i], t2[i]] for i in range(3)]
        out.append([float(v) for row in rows for v in row] + [0.0, 0.0, 0.0, 1.0])  # plain floats, never numpy's
    return out


def relative_blend_transforms(base_transforms, parent_transforms, factor) -> list[list[float]]:
    """A derived driver relative to another one (docs/04 section 5.1): per frame
    T = T_base exp(factor log(T_base^-1 T_of)), i.e. `factor` of the parent's motion as seen from the base. factor 0
    follows the base, factor 1 the parent; with the base at rest it is `blend_transforms`."""
    relative = []
    for b, p in zip(base_transforms, parent_transforms):
        relative.append((np.linalg.inv(np.array(b, dtype=float).reshape(4, 4)) @ np.array(p, dtype=float).reshape(4, 4))
                        .ravel().tolist())
    out = []
    for b, r in zip(base_transforms, blend_transforms(relative, factor)):
        m = np.array(b, dtype=float).reshape(4, 4) @ np.array(r, dtype=float).reshape(4, 4)
        out.append([float(v) for v in m.ravel()])
    return out


def apply(transform, point) -> tuple[float, float, float]:
    """Move a point (mm) by one transform as stored here (column vectors, row by row)."""
    m = transform
    x, y, z = point
    return (
        m[0] * x + m[1] * y + m[2] * z + m[3],
        m[4] * x + m[5] * y + m[6] * z + m[7],
        m[8] * x + m[9] * y + m[10] * z + m[11],
    )


def rigid_problem(m) -> str | None:
    """Why a 16-number transform is not a rigid transform, or None if it is one."""
    if len(m) != 16 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in m):
        return "it is not 16 finite numbers"
    if any(abs(a - b) > RIGID_TOLERANCE for a, b in zip(m[12:16], (0, 0, 0, 1))):
        return "its last row is not 0 0 0 1"
    rows = [m[0:3], m[4:7], m[8:11]]
    for i in range(3):
        for j in range(3):
            dot = sum(rows[i][k] * rows[j][k] for k in range(3))
            if abs(dot - (1.0 if i == j else 0.0)) > RIGID_TOLERANCE:
                return "its rotation part stretches or shears (not orthonormal)"
    (a, b, c), (d, e, f), (g, h, i) = rows
    if a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g) < 0:
        return "its rotation part is a mirror (determinant -1)"
    return None


