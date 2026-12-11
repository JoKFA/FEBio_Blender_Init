"""The strict readers the thin bridge checks a playback export with before it builds anything: JSON without repeated keys
or constants, rows of finite numbers, faces inside them, and the display frame rate. Standard library only."""

import hashlib
import json
import math
import struct


class AttachRefused(ValueError):
    """The attach was refused before anything changed (or was undone whole); the message says why, in English."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _no_repeat(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {key!r} is there twice")
        out[key] = value
    return out


def _no_constant(name):
    raise ValueError(f"{name} is not a JSON number")


def strict_loads(raw: bytes, what: str):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeat, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise AttachRefused(f"{what} is damaged and cannot be read ({exc})") from None


def finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def rows_of(vertices, what: str) -> list:
    """The vertex rows as lists of three finite numbers, else a refusal."""
    if not isinstance(vertices, list) or not vertices or any(
            not isinstance(v, list) or len(v) != 3 or not all(finite(x) for x in v) for v in vertices):
        raise AttachRefused(f"{what}: the vertices are not a list of rows of three finite numbers")
    return vertices


def faces_of(faces, n: int, what: str) -> list:
    if not isinstance(faces, list) or any(
            not isinstance(f, list) or len(f) < 3 or len(set(f)) != len(f)
            or any(type(i) is not int or not 0 <= i < n for i in f) for f in faces):
        raise AttachRefused(f"{what}: a face is not three or more different rows of the {n}")
    return faces


def reference_sha256(vertices: list, faces: list) -> str:
    """store-and-results-interface.md section 4, the fingerprint of a rest surface (the core's
    `scene_view.reference_sha256`): ASRP-REST-1, NUL, u64 vertex count, xyz as little-endian f64, u64 face count, then
    per face the u64 corner count and u64 rows. A negative zero counts as zero; nothing is sorted."""
    raw = bytearray(b"ASRP-REST-1\0" + struct.pack("<Q", len(vertices)))
    for v in vertices:
        raw += struct.pack("<3d", *(x if x else 0.0 for x in v))
    raw += struct.pack("<Q", len(faces))
    for f in faces:
        raw += struct.pack(f"<{len(f) + 1}Q", len(f), *f)
    return sha256(bytes(raw))


def display_rate(fps) -> tuple[int, float]:
    """(fps, fps_base) that give exactly `fps` frames per second in Blender: a whole rate stays whole, another one is
    the next whole number over a base, never rounded down. Zero, a negative, a non-finite rate and a bool are refused."""
    if not finite(fps) or fps <= 0:
        raise AttachRefused(f"Blender cannot show {fps!r} frames per second")
    whole = round(fps)
    pair = (whole, 1.0) if whole >= 1 and abs(fps - whole) <= 1e-9 * fps else (math.ceil(fps), math.ceil(fps) / fps)
    if not 1 <= pair[0] <= 240 or not 0.1 <= pair[1] <= 120:
        raise AttachRefused(f"Blender cannot show {fps:g} frames per second")
    return pair
