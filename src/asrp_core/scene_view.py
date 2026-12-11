"""What the scene revisions and results share about a surface: the strict OBJ reader, the reference fingerprint
of ordered rows and polygons, the world coordinates, and the material fields an edit may change."""

from __future__ import annotations

import hashlib
import io
import math
import struct

import numpy as np

from asrp_core.revision_store import RevisionError

COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}

EDITABLE_MATERIAL = ("material.E_mpa", "material.nu", "material.density_t_per_mm3")
def _invalid(message: str, at=None) -> RevisionError:
    return RevisionError("invalid", message, at)


def read_obj(data: bytes, at: str) -> tuple[list[list[float]], list[list[int]]]:
    """Rows and 0-based polygons the way `asset.coords.read_obj` reads an OBJ (`v` and `f` lines, texture and
    normal indices dropped), then the checks a host needs: finite coordinates, at least three distinct corners per
    face, indices in range."""
    try:
        text = data.decode("utf-8")
        vertices, faces = [], []
        for line in io.StringIO(text, newline=None):
            if line.startswith("v "):
                vertices.append([float(c) for c in line.split()[1:4]])
            elif line.startswith("f "):
                faces.append([int(c.split("/")[0]) - 1 for c in line.split()[1:]])
    except ValueError as exc:
        raise _invalid(f"Unreadable OBJ: {exc}", at) from exc
    for index, row in enumerate(vertices):
        if len(row) != 3 or not all(math.isfinite(c) for c in row):
            raise _invalid(f"Vertex row {index} is not three finite numbers", at)
    for index, face in enumerate(faces):
        if len(set(face)) != len(face):
            raise _invalid(f"Face {index} (0-based, in file order) names a vertex more than once: "
                           f"{[corner + 1 for corner in face]}", at)
        if len(face) < 3:
            raise _invalid(f"Face {index} (0-based, in file order) has fewer than three vertices", at)
        if any(not 0 <= corner < len(vertices) for corner in face):
            raise _invalid(f"Face {index} refers to a vertex outside the {len(vertices)} rows", at)
    return vertices, faces


def reference_sha256(vertices, faces: list[list[int]]) -> str:
    """Spec section 4, the one fingerprint of a rest surface (scene view and results readers): ASRP-REST-1, NUL, u64
    vertex count, xyz as little-endian f64, u64 face count, then per face the u64 corner count and u64 rows. -0.0
    counts as 0.0; nothing is sorted. `vertices` is any (V, 3) array or list of rows."""
    rows = np.asarray(vertices, dtype="<f8").reshape(-1, 3) + 0.0  # + 0.0 folds -0.0 into 0.0
    flat = []
    for face in faces:
        flat.append(len(face))
        flat.extend(face)
    digest = hashlib.sha256(b"ASRP-REST-1\0" + struct.pack("<Q", len(rows)))
    digest.update(np.ascontiguousarray(rows, dtype="<f8").tobytes())
    digest.update(struct.pack("<Q", len(faces)))
    digest.update(np.array(flat, dtype="<u8").tobytes())
    return digest.hexdigest()
